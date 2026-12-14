# Third-Party Notices & Attribution

This project builds upon and includes components from the following open-source projects:

1. **OnmyojiAutoScript (OAS)**
   - Upstream origin: `runhey/OnmyojiAutoScript` (base snapshot commit `d1881b827f126c10eecc6353ba864a306ca2ef10`)
   - License: GNU General Public License v3.0 (GPL-3.0)
   - Usage: Core automation runtime, device abstraction, OCR/template matching engine, and base game task modules (`module/`, `tasks/`, `assets/`).

2. **scrcpy (`web-control/scrcpy-server.jar`)**
   - Upstream origin: `https://github.com/Genymobile/scrcpy` (v3.3.4)
   - License: Apache License 2.0
   - Usage: Android display capture (H.264) and touch/key input injection used by `web-control/`.

3. **Redroid (referenced in `deploy/docker-compose.yml`)**
   - Upstream origin: `https://github.com/remote-android/redroid-doc`
   - Usage: Optional headless Android container image for cloud Linux deployments.
