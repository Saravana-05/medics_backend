# E-Medic Prescription Designer

Double-click `E-Medic Prescription Designer.exe`. It opens the local editor in your default Windows browser with a fictional prescription. Adjust the layout and choose Save in the designer. The tool writes `Data/report_templates/prescription.mrt` under the E-Medic folder. Preview Sample also renders unsaved design changes.

The executable checks its own directory and then `C:\e-medic`. Set `EMEDIX_PROJECT_ROOT` in the launch environment for another installation, and use the same root in the backend. The optional `VITE_STIMULSOFT_LICENSE_KEY` environment variable applies a license to the separate designer.

In E-Medic, open a company book and the OP Desk. Select a patient, enter medicines in the Drug tab, and save. Preview or Print reads the saved prescription from that company book and opens the shared Stimulsoft report viewer. Print and PDF are available there. The layout file is separate from the clinical record. If a custom layout is absent, FastAPI uses `app/report_templates/prescription.mrt`. The local database adds its Doctor’s Desk table on the first record write.

For local development, configure `VITE_BOOKS_API_BASE_URL` with the loopback FastAPI URL. Doctor’s Desk database endpoints are scoped to the loopback backend. The designer executable can start independently of FastAPI for sample editing. To preview saved prescriptions, start the local API and select a company book and patient. The default API port is `8000`; use `EMEDIX_DESIGNER_API_PORT` to override it.

To rebuild, install PyInstaller for the build environment and run `build.ps1` from this directory after installing the frontend’s npm dependencies. Include the prescription MRT with the other report templates when packaging the primary E-Medic application.
