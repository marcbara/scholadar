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

