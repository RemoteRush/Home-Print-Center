# iPhone setup

## Print to Home over Tailscale

This Shortcut works independently of AirPrint discovery. It sends a PDF to Home Print Center. It does not add a printer to the iOS printer picker.

1. With Tailscale connected, open the dashboard in Safari and expand **Print to Home**. Copy the upload address shown there.
2. Create a shortcut named **Print to Home** in Shortcuts. Tap the ⓘ button in the editor toolbar and enable [Show in Share Sheet](https://support.apple.com/en-ke/guide/shortcuts/apd163eb9f95/ios). Accept Images, PDFs and Files.
3. Add **Make PDF** with **Shortcut Input**.
4. Add a separate **URL** action and paste the copied address ending in /api/iphone.
5. Add **Get Contents of URL**. Use the **URL** output of step 4 as the address. Expand the action, choose **POST** and add the header `X-Requested-With` with value `XMLHttpRequest`. Set **Request Body → File**. Clear the File field, tap **Select Variable** and choose **PDF** directly under **Make PDF** in step 3.
6. Add **Open URLs**. Tap **Select Variable** and choose **Contents of URL** from step 5. Save.
7. Turn off Wi-Fi, keep Tailscale connected and share a photo through **Share → Print to Home**. Tap **Discard** to test without printing.
8. Share again, choose your printer, copies and sides, then tap **Print**. If the connection drops after confirmation, check the queue before sharing again. Each new upload creates a separate draft.

For an invalid HTTP request, verify the separate URL action. To inspect the upload result temporarily replace **Open URLs** with **Quick Look** and explicitly select **Contents of URL** as input. A link containing `#review=` means the upload succeeded. Restore **Open URLs** with that same input.

If conversion fails, export the document as a PDF first. A 415 error means the server did not receive a complete PDF. Check the File setting and PDF variable. A 409 means another operation is in progress. A 429 means the draft limit was reached. Discard unused drafts or wait 15 minutes.
