const root = document.body;
const runId = root.dataset.runId;

if (runId) {
  const stage = document.querySelector("#run-stage");
  const detail = document.querySelector("#run-detail");
  const labels = {
    starting: "Preparing the run",
    references: "Syncing known references",
    discovery: "Searching for new work",
    analysis: "Reading new candidates",
    ideas: "Connecting findings",
    report: "Writing the report",
    completed: "Radar complete",
    failed: "Run incomplete"
  };
  const poll = async () => {
    try {
      const response = await fetch(`/api/runs/${runId}`, {headers: {Accept: "application/json"}});
      const data = await response.json();
      const stats = data.stats || {};
      stage.textContent = labels[stats.stage] || stats.stage || data.status;
      if (stats.candidates_total !== undefined) {
        detail.textContent = `${stats.candidates_done || 0} of ${stats.candidates_total} candidates · ${stats.new_relevant_papers || 0} relevant`;
      }
      if (data.error) detail.textContent = data.error;
      if (data.status === "running") window.setTimeout(poll, 1800);
      else window.setTimeout(() => window.location.reload(), 900);
    } catch (_) { window.setTimeout(poll, 3000); }
  };
  poll();
}

document.querySelectorAll("[data-wizard]").forEach((wizard) => {
  const steps = [...wizard.querySelectorAll("[data-step]")];
  const tabs = [...document.querySelectorAll("[data-step-tab]")];
  const markers = [...document.querySelectorAll("[data-step-marker]")];
  let current = Math.max(0, steps.findIndex((step) => step.classList.contains("active")));

  const show = (index) => {
    current = Math.max(0, Math.min(index, steps.length - 1));
    steps.forEach((step, position) => step.classList.toggle("active", position === current));
    tabs.forEach((tab, position) => tab.classList.toggle("active", position === current));
    markers.forEach((marker, position) => marker.classList.toggle("active", position === current));
    window.scrollTo({top: 0, behavior: "smooth"});
  };
  const validCurrentStep = () => {
    const fields = [...steps[current].querySelectorAll("input, textarea, select")];
    const invalid = fields.find((field) => !field.checkValidity());
    if (invalid) invalid.reportValidity();
    return !invalid;
  };
  wizard.querySelectorAll("[data-next]").forEach((button) => button.addEventListener("click", () => {
    if (validCurrentStep()) show(current + 1);
  }));
  wizard.querySelectorAll("[data-back]").forEach((button) => button.addEventListener("click", () => show(current - 1)));
  tabs.forEach((tab, index) => tab.addEventListener("click", () => {
    if (index <= current || validCurrentStep()) show(index);
  }));
});

document.querySelectorAll('input[name="database_mode"]').forEach((radio) => {
  radio.addEventListener("change", () => {
    const panel = document.querySelector("[data-existing-db]");
    if (panel) panel.hidden = radio.value !== "existing";
  });
});

const profileName = document.querySelector("[data-profile-name]");
if (profileName) {
  const updateSummary = () => {
    const name = document.querySelector("[data-summary-name]");
    const description = document.querySelector("[data-summary-description]");
    if (name) name.textContent = profileName.value || "Your new line";
    const descriptionInput = document.querySelector('textarea[name="description"]');
    if (description && descriptionInput) description.textContent = descriptionInput.value || "A configurable radar scoped to your questions and vocabulary.";
  };
  profileName.addEventListener("input", updateSummary);
  document.querySelector('textarea[name="description"]')?.addEventListener("input", updateSummary);
}

document.querySelector("[data-example-profile]")?.addEventListener("click", () => {
  const values = {
    name: "Learning-enhanced vehicle routing",
    description: "Decision-support methods that combine machine learning and optimization for dynamic routing under uncertainty.",
    research_questions: "When do learned policies improve routing decisions under uncertain demand?\nHow can exact optimization safely override a learned heuristic?",
    domains: "combinatorial optimization\ntransportation systems",
    problem_classes: "vehicle routing problem\ndynamic resource allocation",
    methods: "reinforcement learning\nlarge neighborhood search\nmatheuristics",
    keywords: "learning-augmented optimization\nneural combinatorial optimization\ndynamic vehicle routing"
  };
  Object.entries(values).forEach(([field, value]) => {
    const input = document.querySelector(`[name="${field}"]`);
    if (input && !input.value) input.value = value;
  });
  profileName?.dispatchEvent(new Event("input"));
});
