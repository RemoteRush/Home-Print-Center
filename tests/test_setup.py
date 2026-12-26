from pathlib import Path
import sys
import json
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import manage
from manage import devices

IP = "100.64.0.10"
PRINTERS = ["Office", "Studio"]
CONFIG = dict(HPC_BIND_IP4=IP, HPC_QUEUES="Office", HPC_PORT="8784",
              HPC_IPP_HOSTS="", HPC_ESCL_URL="", HPC_WITH_SCAN="0")


class Setup(unittest.TestCase):
    def test_discovery(self):
        sample = "printer Office is idle\nprinter Studio disabled\nprinter -bad is idle"
        self.assertEqual(manage.queues(sample), PRINTERS)

    def test_scanner_detection(self):
        sample = "escl:https://10.0.0.4:443\nescl:http://127.0.0.1\nusb:local\nescl:https://10.0.0.4:443"
        self.assertEqual(manage.scanner_candidates(sample), ["https://10.0.0.4:443"])
        with patch("builtins.input", side_effect=["detect", "1"]), patch.object(manage, "output", return_value=sample):
            self.assertEqual(manage.choose_scanner(), "https://10.0.0.4:443")

    def test_compose_guard(self):
        good = dict(host_ip=IP, protocol="tcp", target=8084, published="8784")
        def verify(ports):
            data = json.dumps({"services":{"print-center":{"ports":ports, "environment":{"HPC_DOC_RETENTION_DAYS":"1"}}}})
            manage.validate_ports(data, IP, "8784")
        verify([good])
        for ports in ([], [good,good], [dict(good, host_ip="0.0.0.0")],
                      [dict(good,protocol="udp")], [dict(good,published="80")]):
            with self.assertRaises(ValueError):
                verify(ports)

    def test_address_guard(self):
        for ip in ("0.0.0.0", "127.0.0.1", "192.168.1.2", "::", "100.128.0.1"):
            with self.assertRaises(ValueError):
                devices.dashboard_host(ip, "8784")

    def test_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / '.env'
            with patch.object(manage, 'CONFIG', path), patch('builtins.input', side_effect=['2,1','','','','']):
                manage.setup(IP, PRINTERS)
                self.assertIn('HPC_QUEUES=Studio,Office', path.read_text())
                with self.assertRaises(ValueError):
                    manage.setup(IP, PRINTERS)

    def test_optional_retention(self):
        for days in ("1", "30", "3650"):
            manage.validate(dict(CONFIG, HPC_DOC_RETENTION_DAYS=days), IP, PRINTERS)
        for days in ("", "0", "-1", "1.5", "3651", "30 days"):
            with self.assertRaises(ValueError):
                manage.validate(dict(CONFIG, HPC_DOC_RETENTION_DAYS=days), IP, PRINTERS)

    def test_safe_config(self):
        manage.validate(CONFIG, IP, PRINTERS)
        manage.validate(dict(CONFIG, HPC_ESCL_URL='https://10.0.0.2:443', HPC_WITH_SCAN='1',
                             HPC_IPP_HOSTS='Office=10.0.0.2'), IP, PRINTERS)
        for field, value in [('HPC_BIND_IP4','0.0.0.0'),('HPC_BIND_IP4','100.64.0.11'),
                             ('HPC_PORT','80'),('HPC_QUEUES','Unknown'),('HPC_WITH_SCAN','1'),
                             ('HPC_IPP_HOSTS','Office=127.0.0.1'), ('HPC_IPP_HOSTS','Other=10.0.0.1')]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                manage.validate(dict(CONFIG, **{field:value}), IP, PRINTERS)

    def test_scanner_origin(self):
        for uri in ('http://localhost','file:///tmp/a','https://10.1.1.1/path',
                    'http://169.254.169.254','https://a:b@10.0.0.1','https://8.8.8.8'):
            with self.assertRaises(ValueError):
                devices.scanner_url(uri)

    @unittest.skipUnless(os.name == "posix", "Unix private permission bits")
    def test_rendered_ports_before_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("".join(f"{key}={value}\n" for key, value in CONFIG.items()))
            path.chmod(0o600)
            with (patch.object(manage, "CONFIG", path),
                  patch.object(manage, "discover", return_value=(IP, PRINTERS)),
                  patch.dict(os.environ, {"HPC_QUEUES":"Other"}, clear=True),
                  patch.object(subprocess, "check_output") as render,
                  patch.object(subprocess, "run") as deploy):
                for ip in ("0.0.0.0", IP):
                    ports = [{"host_ip":ip, "target":8084, "published":"8784"}]
                    model = json.dumps({"services":{"print-center":{"ports":ports, "environment":{"HPC_DOC_RETENTION_DAYS":"1"}}}})
                    def response(cmd, **kwargs):
                        if cmd[:2] == ["git", "rev-parse"]:
                            return "a"*40
                        if cmd[:2] == ["git", "status"]:
                            return b""
                        return model
                    render.side_effect = response
                    if ip != IP:
                        with self.assertRaises(ValueError):
                            manage.run("start")
                        deploy.assert_not_called()
                    else:
                        manage.run("check")
                        deploy.assert_not_called()
                        manage.run("start")
                        deploy.assert_called_once()
                        self.assertEqual(deploy.call_args.kwargs["env"]["HPC_QUEUES"], "Office")
                        if (manage.ROOT / ".git").exists():
                            self.assertEqual(deploy.call_args.kwargs["env"]["HPC_REVISION"], "a"*40)

    def test_production_selection(self):
        with (patch.object(manage, "discover", return_value=(IP, PRINTERS)),
              patch.object(manage, "setup") as setup):
            manage.run("setup", production=True)
            setup.assert_called_once_with(IP, PRINTERS, manage.ROOT / ".env.production")
            manage.run("setup")
            self.assertEqual(setup.call_args.args[-1], manage.CONFIG)

    def test_production_isolation(self):
        project = "home-print-center-production"
        volume = {"name": project + "_state"}
        mount = {"target": "/data", "source": "state", "type": "volume"}
        model = {"name": project, "volumes": {"state": volume},
                 "services": {"print-center": {"volumes": [mount]}}}
        manage.validate_production(model, project)
        for obj, change in ((model, dict(name=manage.PROJECT)),
                            (volume, dict(name=manage.PROJECT + "_state")),
                            (volume, dict(external=True)), (mount, dict(type="bind")),
                            (mount, dict(source="other"))):
            with patch.dict(obj, change), self.assertRaises(ValueError):
                manage.validate_production(model, project)

    def test_queue_names(self):
        for value in ('','a,A','-a','../other','a,b,','one two','a;echo','a' * 128):
            with self.assertRaises(ValueError):
                devices.parse_queues(value)
