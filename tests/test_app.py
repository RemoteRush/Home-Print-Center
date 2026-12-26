"""Never contacts a real printer, CUPS, Docker or a live database."""
import asyncio
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import json
import yaml
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from pypdf import PdfWriter, PdfReader

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'app'), str(ROOT/'scripts')]
with patch.dict(os.environ, HPC_QUEUES="Office,Studio", HPC_ESCL_URL="https://192.168.50.20"):
    import server as s


class API(unittest.TestCase):
    def setUp(self):
        self.d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HPC_BIND_IP4="100.64.0.10", HPC_PORT="8784"))
        for k, v in dict(DATA='data',UPLOADS='data/uploads',DOCS='data/documents',
                         TMP='data/tmp',DB_PATH='data/db/history.db').items():
            self.enterContext(patch.object(s,k,self.d/v))
        self.run = self.enterContext(patch.object(s.subprocess,'run',side_effect=AssertionError('host call')))
        self.enterContext(patch.object(s.ipp_client,'get_printer_attributes',side_effect=AssertionError('printer call')))
        self.client = self.enterContext(TestClient(s.app,base_url='http://100.64.0.10:8784',headers={'Origin':'http://100.64.0.10:8784'}))
        self.key={'X-Idempotency-Key':'example-job'}

    def test_version_check(self):
        path = "/api/updates/check"
        with (patch.object(s.updates, "_cache", None),
              patch.dict(os.environ, HPC_REVISION="a"*40, HPC_DEPLOYMENT="home-print-center-production"),
              patch.object(s.updates.http.client, "HTTPSConnection") as https):
            conn = https.return_value
            reply = conn.getresponse.return_value
            reply.status = 200
            reply.read.return_value = b"b"*40
            self.assertIn(self.client.get(path).status_code, (404, 405))
            self.assertEqual(self.client.post(path, json={}, headers={"Origin":"https://outside.invalid"}).status_code, 403)
            https.assert_not_called()
            for _ in range(2):
                self.assertEqual(self.client.post(path, json={}).json(),
                                 {"installed":"a"*40, "latest":"b"*40, "production":True})
            https.assert_called_once_with("api.github.com", timeout=5)
            conn.request.assert_called_once()
            self.assertEqual(conn.request.call_args.args, ("GET", "/repos/RemoteRush/Home-Print-Center/commits/main"))
            conn.close.assert_called_once()

    def test_version_failure(self):
        with (patch.object(s.updates, "_cache", None),
              patch.dict(os.environ, HPC_REVISION="unknown"),
              patch.object(s.updates.http.client, "HTTPSConnection") as https):
            conn = https.return_value
            conn.getresponse.return_value.status = 200
            conn.getresponse.return_value.read.return_value = b"invalid"
            self.assertIsNone(s.updates.github_head())
            conn.getresponse.return_value.status = 302
            self.assertIsNone(s.updates.github_head())
            conn.request.side_effect = TimeoutError()
            self.assertIsNone(s.updates.check()["latest"])
            self.assertIsNone(s.updates.check()["installed"])
            self.assertEqual(conn.request.call_count, 3)

    def test_no_login(self):
        self.run.side_effect=None
        self.run.return_value=subprocess.CompletedProcess([],0,'','')
        for url in ('admin/config','admin/history','queue'):
            self.assertEqual(self.client.get('/api/'+url).status_code,200,url)
        self.assertEqual(self.client.post('/api/admin/retention',json={'days':5}).status_code,200)
        self.assertEqual(self.client.post('/api/admin/cleanup').status_code,200)
        self.assertNotIn('admin-token',self.client.get('/').text)
        self.assertNotIn('adminHeaders',self.client.get('/app.js').text)

    def test_cross_site(self):
        for url in ('scan','copy','print','queue/cancel','admin/cleanup','admin/retention'):
            for headers in ({'Origin':'https://outside.invalid'}, {'Origin':'null'}, {'Sec-Fetch-Site':'cross-site'}):
                self.assertEqual(self.client.post('/api/'+url,json={},headers=headers).status_code,403,url)
        self.run.assert_not_called()

    def test_hosts(self):
        for host in ("outside.invalid:8784", "localhost:8784", "100.64.0.10:80"):
            self.assertEqual(self.client.get('/api/admin/config', headers={'Host':host}).status_code,400)

    def test_static(self):
        r=self.client.get('/')
        self.assertEqual(r.status_code,200)
        self.assertIn('frame-ancestors',r.headers['content-security-policy'])
        self.assertEqual(self.client.get('/openapi.json').status_code,404)

    def test_shortcut_only(self):
        page = self.client.get('/').text
        self.assertIn('id="phone-guide"', page)
        self.assertIn('id="phone-review"', page)
        self.assertNotIn('airprint', page.lower())
        self.assertNotIn('/api/setup/profiles', self.client.get('/app.js').text)
        for url in ('/api/setup/profiles', '/setup/old-printer-ip.mobileconfig',
                    '/setup/old-printer-tailscale.mobileconfig'):
            self.assertEqual(self.client.get(url).status_code, 404)

    def fake(self,cmd,**kwargs):
        if cmd[0]=='scanimage':
            with PdfWriter() as pdf:
                pdf.add_blank_page(40,40)
                pdf.write(cmd[-1])
        elif cmd[0]=='lp':
            self.assertTrue(Path(cmd[-1]).is_file())
            self.assertEqual(cmd[1:3],['-d','Office'])
        else:
            raise AssertionError(cmd[0])
        return subprocess.CompletedProcess(cmd,0,'request id is Office-27','')

    def share_pdf(self):
        self.client.headers.pop("Origin", None)
        buf=io.BytesIO()
        with PdfWriter() as w:
            w.add_blank_page(40,40)
            w.write(buf)
        r=self.client.post('/api/iphone',headers={'X-Requested-With':'XMLHttpRequest'},
                           content=buf.getvalue())
        self.assertEqual(r.status_code,200,r.text)
        self.assertRegex(r.text,r'^http://100[.]64[.]0[.]10:8784/#review=[0-9a-f]{32}$')
        self.client.headers['Origin']='http://100.64.0.10:8784'
        return r.text.split('=')[1]

    def test_phone_review_and_discard(self):
        uid=self.share_pdf()
        self.assertEqual(self.client.get('/api/iphone/'+uid).json()['status'],'ready')
        self.assertEqual(self.client.get('/api/admin/history').json()['history'],[])
        self.assertEqual(self.client.post('/api/iphone/discard',json={'draft':uid}).status_code,200)
        self.assertEqual(self.client.get('/api/iphone/'+uid).status_code,410)
        self.assertFalse(list(s.TMP.iterdir()))
        self.run.assert_not_called()

    def test_phone_no_duplicate(self):
        uid=self.share_pdf()
        self.run.side_effect=self.fake
        for duplicate in (False,True):
            result=self.client.post('/api/iphone/confirm',
                json={'draft':uid,'copies':2,'sides':'two-sided-long-edge'}).json()
            self.assertEqual(result['duplicate'],duplicate)
            self.assertEqual(result['status'],'submitted')
        self.assertEqual(self.client.get('/api/iphone/'+uid).json()['status'],'submitted')
        self.run.assert_called_once()
        cmd=self.run.call_args.args[0]
        self.assertEqual(cmd[cmd.index('-n')+1],'2')
        self.assertIn('sides=two-sided-long-edge',cmd)

    def test_phone_invalid(self):
        for blob in (b'', b'%PDF-not complete',b'hello'):
            self.assertEqual(self.client.post('/api/iphone',content=blob).status_code,415)
        self.assertFalse(list(s.TMP.iterdir()))
        uid=self.share_pdf()
        for copies,sides in [(0,'one-sided'),(100,'one-sided'),(1,'wrong')]:
            res=self.client.post('/api/iphone/confirm',json={'draft':uid,'copies':copies,'sides':sides})
            self.assertIn(res.status_code,(400,422))
        self.assertEqual(self.client.get('/api/iphone/'+uid).json()['status'],'ready')
        self.run.assert_not_called()

    def test_phone_expiry(self):
        uid=self.share_pdf()
        file=s.TMP/f'phone-{uid}.pdf'
        os.utime(file,(1,1))
        self.assertEqual(self.client.post('/api/iphone/confirm',
            json={'draft':uid,'copies':1,'sides':'one-sided'}).status_code,410)
        s.expire_phone_files()
        self.assertFalse(file.exists())
        self.run.assert_not_called()

    def test_phone_stream_limits(self):
        def chunks():
            yield b'%PDF-1.3'
            yield b'x' * (1024**2)
            yield b'%%EOF'
        with patch.object(s,'MAX_UPLOAD_MB',1):
            self.assertEqual(self.client.post('/api/iphone',content=chunks()).status_code,413)
        self.assertFalse(list(s.TMP.iterdir()))
        with patch.object(s,'MAX_DRAFTS',1):
            self.share_pdf()
            self.assertEqual(self.client.post('/api/iphone',content=b'%PDF-x%%EOF').status_code,429)
        self.run.assert_not_called()

    def test_phone_cross_site(self):
        for url in ('iphone','iphone/confirm','iphone/discard'):
            res=self.client.post('/api/'+url,headers={'origin':'https://outside.invalid',
                'X-Requested-With':'XMLHttpRequest'},content=b'%PDF-x%%EOF')
            self.assertEqual(res.status_code,403)
        self.assertFalse(list(s.TMP.iterdir()))
        self.run.assert_not_called()

    def test_copy_once(self):
        self.run.side_effect=self.fake
        for repeat in (False,True):
            result=self.client.post('/api/copy',json={'idempotency_key':'testcopy'}).json()
            self.assertEqual(result['duplicate'],repeat)
            self.assertEqual(result['cups_job'],'Office-27')
        self.assertEqual(self.run.call_count,2)

    def test_multi(self):
        self.run.side_effect=self.fake
        resp=self.client.post('/api/scan',json={'pages':2,'format':'jpeg','title':'My pages'}).json()
        self.assertEqual(resp['name'],'My pages.pdf')
        saved=self.client.get(resp['download'])
        self.assertEqual(len(PdfReader(io.BytesIO(saved.content)).pages),2)

    def test_scan_timeout(self):
        self.run.side_effect=subprocess.TimeoutExpired('scanimage',3)
        self.assertEqual(self.client.post('/api/scan',json={}).status_code,502)
        self.assertFalse(list(s.TMP.iterdir()))

    def test_print_once(self):
        self.run.side_effect=self.fake
        for duplicate in (False,True):
            r=self.client.post('/api/print',headers=self.key,files={'file':('Doc.txt',b'hello')})
            self.assertEqual(r.json()['duplicate'],duplicate)
        self.run.assert_called_once()
        self.assertEqual(len(list(s.UPLOADS.iterdir())),1)

    def test_rejections(self):
        for filename,data,copies,code in [('x.pdf',b'wrong','1',415),('x.txt',b'','1',400),
                                          ('x.png',b'123','abc',400),('x.txt',b'aaa','100',400)]:
            res=self.client.post('/api/print',headers=self.key,files={'file':(filename,data)},data={'copies':copies})
            self.assertEqual(res.status_code,code)
        self.assertFalse(list(s.UPLOADS.iterdir()))
        self.run.assert_not_called()

    def test_limits(self):
        self.assertEqual(self.client.post('/api/scan',content=b'x'*17000).status_code,413)
        self.assertEqual(self.client.post('/api/print',headers={**self.key,'transfer-encoding':'chunked'},content=b'x').status_code,411)

    def test_allowlist_and_default(self):
        self.assertEqual(self.client.get('/api/devices').json()['queues'], ['Office', 'Studio'])
        for bad in ('Other', '-a', 'Office,Studio', 'Office/extra'):
            res = self.client.get('/api/queue', headers={'X-HPC-Queue':bad})
            self.assertEqual(res.status_code, 400)
        self.run.assert_not_called()
        self.run.return_value = subprocess.CompletedProcess([],0,'','')
        self.run.side_effect = None
        for headers, name in [({'X-HPC-Queue':'Studio'}, 'Studio'), ({}, 'Office')]:
            self.assertEqual(self.client.get('/api/queue',headers=headers).json()['queue'],name)
            self.assertEqual(self.run.call_args.args[0], ['lpstat','-o',name])

    def test_second_printer_and_repeated_confirmation(self):
        uid = self.share_pdf()
        self.run.side_effect = None
        self.run.return_value = subprocess.CompletedProcess([],0,'request id is Studio-52','')
        data = {'draft':uid,'copies':1,'sides':'one-sided'}
        result = self.client.post('/api/iphone/confirm',json=data,headers={'X-HPC-Queue':'Studio'})
        self.assertEqual(result.json()['cups_job'], 'Studio-52')
        self.assertEqual(self.run.call_args.args[0][:3], ['lp','-d','Studio'])
        self.assertTrue(self.client.post('/api/iphone/confirm',json=data).json()['duplicate'])
        self.run.assert_called_once()
        self.assertEqual(self.client.post('/api/queue/cancel',json={'job':'Studio-52'}).status_code,400)
        self.assertEqual(self.client.post('/api/queue/cancel',json={'job':'Studio-52'},
                         headers={'X-HPC-Queue':'Studio'}).status_code,200)

    def test_reject_foreign_job(self):
        self.assertEqual(self.client.post('/api/queue/cancel',json={'job':'Office-9'}).status_code,403)
        self.run.assert_not_called()

    def test_print_only(self):
        with patch.object(s, 'ESCL_URL', ''):
            self.assertFalse(self.client.get('/api/devices').json()['scanner'])
            self.assertEqual(self.client.post('/api/scan', json={}).status_code,409)
            self.run.assert_not_called()

    def test_status_cache_is_per_queue(self):
        self.run.side_effect = None
        self.run.return_value = subprocess.CompletedProcess([],0,'idle','')
        with patch.object(s, '_status_cache', {}):
            for name in ('Office','Studio','Office'):
                result = self.client.get('/api/status',headers={'X-HPC-Queue':name}).json()
                self.assertEqual(result['make_and_model'], name)
                self.assertEqual(result['source'], 'cups')
            self.assertEqual(self.run.call_count, 2)

    def test_cancel(self):
        r=self.client.post('/api/queue/cancel',json={'job':'other-1'})
        self.assertEqual(r.status_code,400)
        self.run.assert_not_called()

    def test_cleanup(self):
        other=self.d/'keep'
        other.write_text('keep')
        with s.db() as con:
            con.execute("INSERT INTO documents VALUES ('bad','scan','bad',?,'text/plain',4,0)",(str(other),))
        s.run_retention()
        self.assertTrue(other.exists())
        with patch.object(s.asyncio,'sleep',side_effect=[None,asyncio.CancelledError]),patch.object(s,'run_retention',return_value={}) as fn:
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(s.retention_loop())
            fn.assert_called_once()

    def test_partial_adf(self):
        def partial(cmd,**kw):
            if 'page2.pdf' in cmd[-1]:
                return subprocess.CompletedProcess(cmd,1,'','No pages')
            return self.fake(cmd,**kw)
        self.run.side_effect=partial
        r=self.client.post('/api/scan',json={'pages':2,'source':'ADF'})
        self.assertIn('1 of 2',r.json()['warning'])

    def test_script_client(self):
        del self.client.headers['Origin']
        self.assertEqual(self.client.post('/api/admin/cleanup').status_code,403)
        self.assertEqual(self.client.post('/api/admin/cleanup',headers={'X-Requested-With':'XMLHttpRequest'}).status_code,200)

    def test_timeout_no_reprint(self):
        self.run.side_effect=subprocess.TimeoutExpired('lp',30)
        for repeat in (False,True):
            r=self.client.post('/api/print',headers=self.key,files={'file':('x.txt',b'hello')})
            self.assertEqual(r.json()['status'],'failed')
            self.assertEqual(r.json()['duplicate'],repeat)
        self.run.assert_called_once()

    def test_ipp_request_id(self):
        # Previously a full unsigned word could be zero or negative on the wire.
        for raw in (0, 1, 0x7fffffff, 0x80000000, 0xffffffff, (1 << 128) - 1):
            with patch.object(s.ipp_client.uuid, 'uuid4') as generate:
                generate.return_value.int = raw
                packet = s.ipp_client.build_get_printer_attributes_request("ipp://printer/ipp/print")
                self.assertGreater(int.from_bytes(packet[4:8], "big", signed=True), 0)
                self.assertEqual(packet[2:4], b'\x00\x0b')

    def test_ipp_bounds(self):
        with self.assertRaises(s.ipp_client.IppError):
            s.ipp_client._parse(b'\x42\x00\x01a\x00\xffX')


class Maintenance(unittest.TestCase):
    def test_restart_preserves_migrated_retention(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HPC_DOC_RETENTION_DAYS="30"):
            data = Path(tmp)
            with patch.multiple(s, DATA=data, UPLOADS=data/"uploads", DOCS=data/"documents",
                                TMP=data/"tmp", DB_PATH=data/"db/history.db"):
                async def exercise():
                    async with s.lifespan(s.app):
                        for age in (2, 31):
                            path = s.DOCS / f"{age}.pdf"
                            path.write_bytes(b"sample")
                            with s.db() as con:
                                con.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?)",
                                            (str(age), "scan", path.name, str(path), "application/pdf",
                                             6, s.time.time() - age * 86400))
                    async with s.lifespan(s.app):
                        self.assertEqual(s.available_devices()["retention"], 30)
                        self.assertEqual((await s.admin_config())["retention_days"], 30)
                        self.assertTrue((s.DOCS / "2.pdf").is_file())
                        self.assertFalse((s.DOCS / "31.pdf").exists())
                        await s.admin_retention(s.RetentionRequest(days=15))
                    async with s.lifespan(s.app):
                        self.assertEqual(s.available_devices()["retention"], 15)
                        self.assertEqual(s.run_retention()["retention_days"], 15)
                        self.assertTrue((s.DOCS / "2.pdf").is_file())
                asyncio.run(exercise())

    def test_container(self):
        cfg=yaml.safe_load((ROOT/'compose.yaml').read_text(encoding='utf8'))['services']['print-center']
        self.assertNotIn('secrets',cfg)
        self.assertNotIn('HPC_ADMIN_TOKEN_FILE',cfg['environment'])
        self.assertEqual(cfg['environment']['HPC_DOC_RETENTION_DAYS'], '${HPC_DOC_RETENTION_DAYS-1}')
        self.assertEqual(cfg['mem_limit'],'96m')
        self.assertTrue(cfg['read_only'])
        self.assertEqual(cfg['cap_drop'],['ALL'])
        self.assertEqual(cfg['user'],'1000:1000')
        self.assertTrue(all(p.endswith(':8084') for p in cfg['ports']))
        cmd=json.loads((ROOT/'app/Dockerfile').read_text().split('CMD ')[1])
        compile(cmd[2],'Docker CMD','exec')

    def test_socket_refresh_mount(self):
        service = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["print-center"]
        binds = [v for v in service["volumes"] if isinstance(v, dict)]
        self.assertEqual(len(binds), 1)
        self.assertEqual(binds[0]["source"], "/run/cups")
        self.assertEqual(binds[0]["target"], "/run/cups")
        self.assertTrue(binds[0]["read_only"])
        self.assertFalse(binds[0]["bind"]["create_host_path"])
        self.assertEqual(service["environment"]["CUPS_SERVER"], "/run/cups/cups.sock")
        self.assertTrue(any(m.startswith("/run/cups/certs:") and "mode=0000" in m
                            for m in service["tmpfs"]))

    def test_standalone_dashboard(self):
        import re
        html=(ROOT/'app/static/index.html').read_text(encoding='utf8')
        js=(ROOT/'app/static/app.js').read_text(encoding='utf8')
        self.assertTrue(set(re.findall(r'\$\("#([\w-]+)"\)',js)) <= set(re.findall(r'id="([\w-]+)"',html)))
        self.assertNotIn('localStorage.setItem("token"',js)
