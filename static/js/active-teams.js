import { apiGet } from "./api.js";
import { showError, showWarnings, clearAlerts, el, eventLink, teamLink } from "./ui.js";
import { programTableClass } from "./theme.js";
import { includes as showProgram } from "./program-filter.js";

export const REFRESH_MS = 5 * 60 * 1000;

function formatRank(rank) {
  return rank == null ? "--" : String(rank);
}

function formatScore(score, attempts) {
  if (score == null) return "-- (0/3)";
  return `${score} (${attempts ?? 0}/3)`;
}

// Driver + Autonomous; "--" until at least one has been run.
function formatCombined(driver, auto) {
  if (driver == null && auto == null) return "--";
  return String((driver ?? 0) + (auto ?? 0));
}

function renderProgramTable(container, groups, programAbbr, label) {
  container.innerHTML = "";
  if (!groups || groups.length === 0) return;

  container.appendChild(el("h5", { className: "mt-3", text: label }));

  const table = el("table", { className: "table table-bordered table-sm align-middle" });
  const thead = el("thead", { className: programTableClass(programAbbr) }, [
    el("tr", {}, [
      el("th", { text: "Team" }),
      el("th", { text: "Rank" }),
      el("th", { text: "Finals Rank" }),
      el("th", { text: "Skills Rank" }),
      el("th", { text: "Combined" }),
      el("th", { text: "Driver" }),
      el("th", { text: "Autonomous" }),
    ]),
  ]);
  const tbody = el("tbody");
  groups.forEach((group) => {
    tbody.appendChild(
      el("tr", {}, [
        el(
          "td",
          { colSpan: 7, className: "table-group-header fw-semibold" },
          eventLink(group.eventName, group.sku)
        ),
      ])
    );
    group.teams.forEach((team) => {
      const badge = teamLink(team.number, programAbbr);
      tbody.appendChild(
        el("tr", {}, [
          el("td", {}, badge),
          el("td", { text: formatRank(team.eventRank) }),
          // VIQRC: finals rank. V5RC: elimination result, e.g. "Semifinalist".
          el("td", { text: formatRank(team.finals) }),
          el("td", { text: formatRank(team.skillsRank) }),
          el("td", { text: formatCombined(team.driverScore, team.autoScore) }),
          el("td", { text: formatScore(team.driverScore, team.driverAttempts) }),
          el("td", { text: formatScore(team.autoScore, team.autoAttempts) }),
        ])
      );
    });
  });
  table.appendChild(thead);
  table.appendChild(tbody);
  container.appendChild(table);
}

export async function load() {
  const alerts = document.getElementById("active-teams-alerts");
  const iqContainer = document.getElementById("active-teams-iq");
  const v5Container = document.getElementById("active-teams-v5");
  const emptyMsg = document.getElementById("active-teams-empty");
  const noneToday = document.getElementById("active-teams-none-today");

  clearAlerts(alerts);
  noneToday.classList.add("d-none");
  emptyMsg.classList.add("d-none");

  try {
    const data = await apiGet("/api/active-teams");
    if (!data.teamsConfigured) {
      iqContainer.innerHTML = "";
      v5Container.innerHTML = "";
      emptyMsg.classList.remove("d-none");
      return;
    }

    const iqGroups = showProgram("VIQRC") ? data.IQ || [] : [];
    const v5Groups = showProgram("V5RC") ? data.V5 || [] : [];
    renderProgramTable(iqContainer, iqGroups, "VIQRC", "VEX IQ Robotics Competition");
    renderProgramTable(v5Container, v5Groups, "V5RC", "VEX V5 Robotics Competition");
    showWarnings(alerts, data.warnings);

    if (iqGroups.length === 0 && v5Groups.length === 0) noneToday.classList.remove("d-none");
  } catch (err) {
    showError(alerts, err.message || "Failed to load active teams.");
  }
}
