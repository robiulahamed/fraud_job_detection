const DEFAULT_API_URL = "http://127.0.0.1:8000/api";
const DEFAULT_WEB_URL = "http://127.0.0.1:5173";

const el = {
  healthBadge: document.getElementById("healthBadge"),
  toggleSettingsBtn: document.getElementById("toggleSettingsBtn"),
  settingsPanel: document.getElementById("settingsPanel"),
  apiUrlInput: document.getElementById("apiUrlInput"),
  webUrlInput: document.getElementById("webUrlInput"),
  saveSettingsBtn: document.getElementById("saveSettingsBtn"),
  resetSettingsBtn: document.getElementById("resetSettingsBtn"),
  extractSource: document.getElementById("extractSource"),
  regrabBtn: document.getElementById("regrabBtn"),
  clearBtn: document.getElementById("clearBtn"),
  titleInput: document.getElementById("titleInput"),
  textInput: document.getElementById("textInput"),
  charCount: document.getElementById("charCount"),
  saveHistoryInput: document.getElementById("saveHistoryInput"),
  scanBtn: document.getElementById("scanBtn"),
  errorBox: document.getElementById("errorBox"),
  resultSection: document.getElementById("resultSection"),
  assessmentBanner: document.getElementById("assessmentBanner"),
  assessmentTitle: document.getElementById("assessmentTitle"),
  assessmentPill: document.getElementById("assessmentPill"),
  assessmentReason: document.getElementById("assessmentReason"),
  disagreementNote: document.getElementById("disagreementNote"),
  mlClass: document.getElementById("mlClass"),
  mlScore: document.getElementById("mlScore"),
  mlThreshold: document.getElementById("mlThreshold"),
  warningsBlock: document.getElementById("warningsBlock"),
  warningsCount: document.getElementById("warningsCount"),
  warningsList: document.getElementById("warningsList"),
  featuresBlock: document.getElementById("featuresBlock"),
  featuresList: document.getElementById("featuresList"),
  openWebBtn: document.getElementById("openWebBtn"),
};

function normalizeBaseUrl(url, fallback) {
  const cleaned = (url || "").trim().replace(/\/+$/, "");
  return cleaned || fallback;
}

async function getConfig() {
  const stored = await chrome.storage.local.get([
    "apiBaseUrl",
    "webBaseUrl",
    "jobshieldSessionId",
  ]);
  let sessionId = stored.jobshieldSessionId;
  if (!sessionId || !/^[A-Za-z0-9_-]{8,64}$/.test(sessionId)) {
    sessionId =
      typeof crypto !== "undefined" && crypto.randomUUID
        ? crypto.randomUUID().replace(/-/g, "")
        : `ext_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
    await chrome.storage.local.set({ jobshieldSessionId: sessionId });
  }
  return {
    apiBaseUrl: normalizeBaseUrl(stored.apiBaseUrl, DEFAULT_API_URL),
    webBaseUrl: normalizeBaseUrl(stored.webBaseUrl, DEFAULT_WEB_URL),
    sessionId,
  };
}

function updateCharCount() {
  el.charCount.textContent = `${el.textInput.value.length.toLocaleString()} chars`;
}

function showError(msg) {
  el.errorBox.textContent = msg;
  el.errorBox.classList.remove("hidden");
}

function clearError() {
  el.errorBox.textContent = "";
  el.errorBox.classList.add("hidden");
}

async function checkHealth() {
  const { apiBaseUrl } = await getConfig();
  el.healthBadge.textContent = "Checking...";
  el.healthBadge.className = "health-badge";
  try {
    const res = await fetch(`${apiBaseUrl}/health`, { method: "GET" });
    if (!res.ok) throw new Error("Unhealthy");
    el.healthBadge.textContent = "API Online";
    el.healthBadge.className = "health-badge online";
  } catch {
    el.healthBadge.textContent = "API Offline";
    el.healthBadge.className = "health-badge offline";
  }
}

// Executed inside the active browser tab via chrome.scripting.executeScript
function extractJobTextFromPage() {
  const selection = window.getSelection ? window.getSelection().toString().trim() : "";
  const titleSelectors = [
    ".job-details-jobs-unified-top-card__job-title h1",
    ".jobs-unified-top-card__job-title",
    "[data-testid='jobsearch-JobInfoHeader-title']",
    "h1",
  ];
  let title = "";
  for (const sel of titleSelectors) {
    const node = document.querySelector(sel);
    if (node && node.innerText && node.innerText.trim().length > 2) {
      title = node.innerText.trim().slice(0, 200);
      break;
    }
  }
  if (!title && document.title) {
    title = document.title.split("|")[0].split(" - ")[0].trim().slice(0, 200);
  }

  if (selection.length >= 30) {
    return {
      source: "selected",
      title,
      text: selection.slice(0, 28000),
    };
  }

  const descSelectors = [
    ".jobs-description__content",
    ".jobs-box__html-content",
    "#jobDescriptionText",
    "[data-test='jobDescriptionText']",
    "[class*='job-description']",
    "[id*='job-description']",
    "article",
    "main",
  ];

  for (const sel of descSelectors) {
    const node = document.querySelector(sel);
    if (node && node.innerText && node.innerText.trim().length >= 80) {
      return {
        source: "page_section",
        title,
        text: node.innerText.trim().slice(0, 28000),
      };
    }
  }

  const fallback = document.body && document.body.innerText ? document.body.innerText.trim() : "";
  return {
    source: fallback ? "full_page" : "empty",
    title,
    text: fallback.slice(0, 28000),
  };
}

async function grabFromActiveTab() {
  el.extractSource.textContent = "Reading active tab...";
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab || !tab.id || !tab.url || /^(chrome|edge|about|chrome-extension):/i.test(tab.url)) {
      el.extractSource.textContent = "Paste job text below (restricted tab)";
      return;
    }
    const results = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: extractJobTextFromPage,
    });
    const payload = results && results[0] ? results[0].result : null;
    if (!payload || !payload.text) {
      el.extractSource.textContent = "No text detected — paste circular below";
      return;
    }
    if (payload.title && !el.titleInput.value.trim()) {
      el.titleInput.value = payload.title;
    } else if (payload.title) {
      el.titleInput.value = payload.title;
    }
    el.textInput.value = payload.text;
    updateCharCount();

    const labels = {
      selected: "Extracted selected text",
      page_section: "Auto-extracted job section",
      full_page: "Auto-extracted page text",
      empty: "Paste job text below",
    };
    el.extractSource.textContent = labels[payload.source] || "Extracted page text";
  } catch {
    el.extractSource.textContent = "Could not access page — paste text below";
  }
}

function renderResult(data, webBaseUrl) {
  el.resultSection.classList.remove("hidden");

  const assess = data.overall_assessment || "Low concern";
  const bannerClass =
    assess === "High concern" ? "high" : assess === "Review recommended" ? "review" : "low";
  el.assessmentBanner.className = `assessment-banner ${bannerClass}`;
  el.assessmentTitle.textContent = `Overall Assessment`;
  el.assessmentPill.textContent = assess;
  el.assessmentReason.textContent = data.overall_assessment_reason || "";

  if (data.disagreement_detected && data.disagreement_note) {
    el.disagreementNote.textContent = data.disagreement_note;
    el.disagreementNote.classList.remove("hidden");
  } else {
    el.disagreementNote.classList.add("hidden");
  }

  el.mlClass.textContent = `${data.classification} (${data.risk_level} Risk)`;
  el.mlScore.textContent = `${Number(data.risk_score).toFixed(2)}%`;
  el.mlThreshold.textContent = `Threshold: ${(Number(data.threshold_used) * 100).toFixed(2)}%`;

  const warnings = data.independent_warnings || [];
  if (warnings.length > 0) {
    el.warningsCount.textContent = String(warnings.length);
    el.warningsList.innerHTML = "";
    for (const w of warnings.slice(0, 5)) {
      const li = document.createElement("li");
      li.className = `warning-item ${w.severity === "high" ? "high" : "medium"}`;
      const strong = document.createElement("strong");
      strong.textContent = `[${w.severity.toUpperCase()}] ${w.title}`;
      const span = document.createElement("span");
      span.textContent = `"${w.matched_evidence || w.matched_text}"`;
      li.appendChild(strong);
      li.appendChild(span);
      el.warningsList.appendChild(li);
    }
    el.warningsBlock.classList.remove("hidden");
  } else {
    el.warningsBlock.classList.add("hidden");
  }

  const pos = (data.top_positive_features || []).slice(0, 3);
  const neg = (data.top_negative_features || []).slice(0, 3);
  if (pos.length > 0 || neg.length > 0) {
    el.featuresList.innerHTML = "";
    for (const f of pos) {
      const chip = document.createElement("span");
      chip.className = "feat-chip pos";
      chip.textContent = `${f.feature.replace(/^Text phrase:\s*/, "")} (+${f.margin_contribution.toFixed(2)})`;
      el.featuresList.appendChild(chip);
    }
    for (const f of neg) {
      const chip = document.createElement("span");
      chip.className = "feat-chip neg";
      chip.textContent = `${f.feature.replace(/^Text phrase:\s*/, "")} (${f.margin_contribution.toFixed(2)})`;
      el.featuresList.appendChild(chip);
    }
    el.featuresBlock.classList.remove("hidden");
  } else {
    el.featuresBlock.classList.add("hidden");
  }

  if (data.history_id !== null && data.history_id !== undefined) {
    el.openWebBtn.href = `${webBaseUrl}/results/${data.history_id}`;
    el.openWebBtn.textContent = "Open Full Report in Web App";
  } else {
    el.openWebBtn.href = `${webBaseUrl}/scanner`;
    el.openWebBtn.textContent = "Open JobShield Web App";
  }
}

async function runScan() {
  clearError();
  const text = el.textInput.value.trim();
  if (text.length < 20) {
    showError("Please provide at least 20 characters of job text to analyze.");
    return;
  }

  const { apiBaseUrl, webBaseUrl, sessionId } = await getConfig();
  el.scanBtn.disabled = true;
  el.scanBtn.textContent = "Scanning...";

  try {
    const res = await fetch(`${apiBaseUrl}/predict`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-JobShield-Session": sessionId,
      },
      body: JSON.stringify({
        scan_mode: "quick",
        save_history: el.saveHistoryInput.checked,
        title: el.titleInput.value.trim() || undefined,
        full_text: text,
      }),
    });

    const data = await res.json();
    if (!res.ok) {
      const msg = typeof data?.detail === "string" ? data.detail : `Request failed (${res.status})`;
      throw new Error(msg);
    }
    renderResult(data, webBaseUrl);
  } catch (err) {
    showError(
      err instanceof Error
        ? err.message
        : "Cannot reach JobShield API. Make sure the backend is running."
    );
  } finally {
    el.scanBtn.disabled = false;
    el.scanBtn.textContent = "Analyze Job";
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  const cfg = await getConfig();
  el.apiUrlInput.value = cfg.apiBaseUrl;
  el.webUrlInput.value = cfg.webBaseUrl;

  el.textInput.addEventListener("input", updateCharCount);
  el.regrabBtn.addEventListener("click", grabFromActiveTab);
  el.clearBtn.addEventListener("click", () => {
    el.titleInput.value = "";
    el.textInput.value = "";
    el.resultSection.classList.add("hidden");
    clearError();
    updateCharCount();
  });

  el.toggleSettingsBtn.addEventListener("click", () => {
    el.settingsPanel.classList.toggle("hidden");
  });

  el.saveSettingsBtn.addEventListener("click", async () => {
    await chrome.storage.local.set({
      apiBaseUrl: normalizeBaseUrl(el.apiUrlInput.value, DEFAULT_API_URL),
      webBaseUrl: normalizeBaseUrl(el.webUrlInput.value, DEFAULT_WEB_URL),
    });
    el.settingsPanel.classList.add("hidden");
    await checkHealth();
  });

  el.resetSettingsBtn.addEventListener("click", async () => {
    el.apiUrlInput.value = DEFAULT_API_URL;
    el.webUrlInput.value = DEFAULT_WEB_URL;
    await chrome.storage.local.set({
      apiBaseUrl: DEFAULT_API_URL,
      webBaseUrl: DEFAULT_WEB_URL,
    });
    await checkHealth();
  });

  el.scanBtn.addEventListener("click", runScan);

  await Promise.all([checkHealth(), grabFromActiveTab()]);
});
