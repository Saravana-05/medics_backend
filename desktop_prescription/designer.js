const surface = document.getElementById("surface");
const status = document.getElementById("status");
const editButton = document.getElementById("design");
const previewButton = document.getElementById("preview");
const book = document.getElementById("book");
const patient = document.getElementById("patient");
const databasePreview = document.getElementById("database-preview");
const refreshBooks = document.getElementById("refresh-books");
let patientRequest;
let control;
let designer;
let draft;

async function loadJson(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) throw new Error((await response.text()) || `Request failed (${response.status}).`);
  return response.status === 204 ? null : response.json();
}

function updatePreviewButton() {
  databasePreview.disabled = !book.value || !patient.value || editButton.disabled;
}

async function loadPatients() {
  patientRequest?.abort();
  const controller = new AbortController();
  patientRequest = controller;
  patient.replaceChildren(new Option("Select patient", ""));
  patient.disabled = true;
  updatePreviewButton();
  if (!book.value) return;
  try {
    const rows = await loadJson(`patients?${new URLSearchParams({ book: book.value })}`, { signal: controller.signal });
    if (controller.signal.aborted) return;
    for (const row of rows) patient.add(new Option(`${row.name} (${row.number})`, row.id));
    patient.disabled = !rows.length;
    status.textContent = rows.length ? "Select a patient to preview their saved prescription." : "No saved prescriptions in this book. Save one in E-Medic OP Desk first.";
  } catch (error) {
    if (!controller.signal.aborted) status.textContent = error.message;
  }
}

async function loadBooks() {
  const previous = book.value;
  book.disabled = refreshBooks.disabled = true;
  try {
    const books = await loadJson("books");
    book.replaceChildren(new Option("Select company", ""));
    for (const item of books) book.add(new Option(item.name, item.code));
    book.value = books.some(item => item.code === previous) ? previous : books.length === 1 ? books[0].code : "";
    if (!books.length) status.textContent = "No company books were found in E-Medic.";
    else await loadPatients();
  } catch (error) {
    status.textContent = error.message;
  } finally {
    book.disabled = book.options.length < 2;
    refreshBooks.disabled = false;
  }
}

async function openReport(edit, dataUrl = "sample.json") {
  editButton.disabled = previewButton.disabled = databasePreview.disabled = true;
  try {
    if (designer) draft = JSON.parse(designer.report.saveToJsonString());
    const [template, sample, configuration] = await Promise.all([
      draft ?? loadJson("template"),
      loadJson(dataUrl), loadJson("configuration"),
    ]);
    if (configuration.license) Stimulsoft.Base.StiLicense.key = configuration.license;
    const report = new Stimulsoft.Report.StiReport();
    report.load(JSON.stringify(template));
    const data = new Stimulsoft.System.Data.DataSet("ReportData");
    data.readJson(JSON.stringify(sample));
    report.dictionary.databases.clear();
    report.regData("ReportData", "ReportData", data);
    control?.dispose?.();
    surface.replaceChildren();
    if (edit) {
      report.dictionary.synchronize();
      const options = new Stimulsoft.Designer.StiDesignerOptions();
      options.width = options.height = "100%";
      options.appearance.showSaveDialog = false;
      options.toolbar.showSaveButton = true;
      options.toolbar.showFileMenuNew = false;
      options.toolbar.showFileMenuOpen = false;
      options.toolbar.showFileMenuSaveAs = false;
      designer = new Stimulsoft.Designer.StiDesigner(options, "PrescriptionDesigner", false);
      designer.report = report;
      designer.onSaveReport = async (args, done) => {
        args.async = true;
        args.preventDefault = true;
        try {
          const document = JSON.parse(args.report.saveToJsonString());
          if (document.Dictionary) delete document.Dictionary.Databases;
          await loadJson("template", {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-Prescription-Designer": "1" },
            body: JSON.stringify(document),
          });
          status.textContent = "Saved. The next prescription preview in E-Medic will use this layout.";
        } catch (error) {
          status.textContent = error.message;
        } finally {
          (done ?? args.callback)?.();
        }
      };
      control = designer;
    } else {
      designer = null;
      const options = new Stimulsoft.Viewer.StiViewerOptions();
      options.width = options.height = "100%";
      options.toolbar.showPrintButton = true;
      options.toolbar.showSaveButton = true;
      const viewer = new Stimulsoft.Viewer.StiViewer(options, "PrescriptionSample", false);
      viewer.report = report;
      control = viewer;
    }
    control.renderHtml(surface);
    editButton.setAttribute("aria-pressed", String(edit));
    previewButton.setAttribute("aria-pressed", String(!edit));
    status.textContent = edit ? "Edit the layout and click Save to apply it in E-Medic."
      : dataUrl === "sample.json" ? "Sample prescription."
      : "Saved prescription from the selected company book.";
  } catch (error) {
    status.textContent = error.message;
  } finally {
    editButton.disabled = previewButton.disabled = false;
    updatePreviewButton();
  }
}

editButton.onclick = () => { if (!designer) void openReport(true); };
previewButton.onclick = () => { void openReport(false); };
book.onchange = () => { void loadPatients(); };
patient.onchange = updatePreviewButton;
refreshBooks.onclick = () => { void loadBooks(); };
databasePreview.onclick = () => {
  void openReport(false, `prescription?${new URLSearchParams({ book: book.value, patient: patient.value })}`);
};
void openReport(true).then(loadBooks);
