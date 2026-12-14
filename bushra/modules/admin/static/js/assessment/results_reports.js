const branchSelect = document.getElementById("results-branch");
const gradeSelect = document.getElementById("results-grade");
const streamSelect = document.getElementById("results-stream");
const yearSelect = document.getElementById("results-year");
const examSelect = document.getElementById("results-exam");
const subjectSelect = document.getElementById("results-subject");

function hideDownloadButton() {
  const downloadBtn = document.getElementById("generate-pdf-btn");
  if (downloadBtn) downloadBtn.classList.add("d-none");
}

// Populate a select element
function populateSelect(
  selectEl,
  items,
  placeholder = "--Select--",
  textKey = "name",
) {
  selectEl.innerHTML = `<option value="">${placeholder}</option>`;
  items.forEach((item) => {
    const opt = document.createElement("option");
    opt.value = item.id;
    opt.textContent = item[textKey] || item.name || item.grade_form;
    selectEl.appendChild(opt);
  });
}

// Fetch grades when branch changes
branchSelect.addEventListener("change", function () {
  hideDownloadButton();
  const branchId = this.value;
  gradeSelect.innerHTML = '<option value="">--Select Grade--</option>';
  streamSelect.innerHTML = '<option value="">All</option>';
  examSelect.innerHTML = '<option value="">--Select Exam--</option>';
  yearSelect.value = "";
  subjectSelect.innerHTML = '<option value="">--Select Subject--</option>';

  if (!branchId) return;

  fetch(`/admin/api/grades/${branchId}`)
    .then((res) => res.json())
    .then((data) =>
      populateSelect(gradeSelect, data, "Select Grade", "grade_form"),
    );
});

function fillSavedYears(selectEl, years) {
  const selected = selectEl.value;
  selectEl.innerHTML = '<option value="">Current class</option>';
  (years || []).forEach((year) => {
    const opt = document.createElement("option");
    opt.value = year;
    opt.textContent = year;
    if (String(year) === String(selected)) opt.selected = true;
    selectEl.appendChild(opt);
  });
}

function fillStreamOptions(selectEl, streams, emptyLabel) {
  const selected = selectEl.value;
  selectEl.innerHTML = `<option value="">${emptyLabel}</option>`;
  (streams || []).forEach((name) => {
    const opt = document.createElement("option");
    opt.value = name;
    opt.textContent = name;
    if (name === selected) opt.selected = true;
    selectEl.appendChild(opt);
  });
  if (![...selectEl.options].some((opt) => opt.value === selected)) {
    selectEl.value = "";
  }
}

function loadResultExams() {
  const branchId = branchSelect.value;
  const classId = gradeSelect.value;
  examSelect.innerHTML = '<option value="">--Select Exam--</option>';
  subjectSelect.innerHTML = '<option value="">--Select Subject--</option>';
  if (!branchId || !classId) {
    fillSavedYears(yearSelect, []);
    return;
  }
  const params = new URLSearchParams({
    branch_id: branchId,
    class_id: classId,
  });
  if (yearSelect.value) params.set("year", yearSelect.value);
  fetch(`/admin/api/exams?${params}`)
    .then((res) => res.json())
    .then((data) => {
      const exams = Array.isArray(data) ? data : data.exams || [];
      const years = Array.isArray(data) ? [] : data.years || [];
      const streams = Array.isArray(data) ? null : data.streams;
      fillSavedYears(yearSelect, years);
      if (streams) fillStreamOptions(streamSelect, streams, "All");
      populateSelect(examSelect, exams, "--Select Exam--");
    });
}

// When grade changes, fetch exams for the current class.
// Stream names arrive with that response, so a saved year can replace them.
gradeSelect.addEventListener("change", function () {
  hideDownloadButton();
  streamSelect.innerHTML = '<option value="">All</option>';
  subjectSelect.innerHTML = '<option value="">--Select Subject--</option>';
  yearSelect.value = "";
  loadResultExams();
});

yearSelect.addEventListener("change", function () {
  hideDownloadButton();
  loadResultExams();
});

streamSelect.addEventListener("change", hideDownloadButton);

// When exam changes, fetch subjects
examSelect.addEventListener("change", function () {
  hideDownloadButton();
  const branchId = branchSelect.value;
  const classId = gradeSelect.value;
  const stream = streamSelect.value || null;
  const examId = this.value;

  subjectSelect.innerHTML = '<option value="">--Select Subject--</option>';

  if (!branchId || !classId || !examId) return;

  fetch(
    `/admin/api/subjects?branch_id=${branchId}&class_id=${classId}&stream=${stream}`,
  )
    .then((res) => res.json())
    .then((data) => populateSelect(subjectSelect, data, "--Select Subject--"));
});

fetch("/admin/api/branches")
  .then((res) => res.json())
  .then((data) => {
    if (!branchSelect) return;
    if (window.BushraSchoolSelect) {
      window.BushraSchoolSelect.fill(branchSelect, data, "Select School");
    } else {
      populateSelect(branchSelect, data, "Select School");
    }
  });
