"use strict";
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const pct = x => (100 * x).toFixed(x < 0.1 ? 1 : 0) + "%";
const LABEL = {PLAT:"Plat", ATTELE:"Trot attelé", MONTE:"Trot monté", OBSTACLE:"Obstacle"};
let state = {tab: "PLAT", index: null, stats: null, learning: null};

async function j(path) {
  try { const r = await fetch(path, {cache: "no-cache"}); if (!r.ok) throw 0; return await r.json(); }
  catch { return null; }
}
function hhmm(ts) { return ts ? new Date(ts).toLocaleTimeString("fr-FR", {hour: "2-digit", minute: "2-digit"}) : ""; }

async function init() {
  state.index = await j("data/index.json");
  state.stats = await j("data/stats.json");
  state.learning = await j("data/learning.json");
  $("#date").textContent = state.index ? "Pronostics du " + new Date(state.index.date).toLocaleDateString("fr-FR", {weekday: "long", day: "numeric", month: "long"}) : "";
  document.querySelectorAll("#tabs button").forEach(b => b.onclick = () => {
    document.querySelectorAll("#tabs button").forEach(x => x.classList.toggle("on", x === b));
    state.tab = b.dataset.d; render();
  });
  render();
}

function render() {
  const app = $("#app");
  if (state.tab === "BILAN") return bilan(app);
  if (!state.index) { app.innerHTML = '<div class="card">Aucune donnée pour le moment. Les pronostics sont générés chaque matin.</div>'; return; }
  const races = state.index.races.filter(r => r.discipline === state.tab);
  if (!races.length) { app.innerHTML = `<div class="card">Pas de course de ${LABEL[state.tab]} aujourd'hui.</div>`; return; }
  const by = {};
  races.forEach(r => (by[`R${r.reunion} · ${r.hippodrome}`] ||= []).push(r));
  app.innerHTML = Object.entries(by).map(([k, rs]) => `<h2>${esc(k)}</h2>` + rs.map(r => `
    <div class="card race" data-id="${esc(r.race_id)}">
      <div class="row"><b>C${r.course}</b><span class="sp">${esc(r.name || "")}</span><span class="mut">${hhmm(r.start_ts)}</span></div>
      <div class="mut">${r.distance} m · ${esc(r.going || r.track_type || "")} · ${r.n} partants</div>
      <div style="margin-top:6px">${r.picks.map(p => `<span class="num">${p.num}</span> <b>${esc(p.name)}</b>
        ${p.role ? `<span class="pill ${p.role}">${p.role}</span>` : ""} <span class="mut">${p.confidence}%</span>`).join("<br>")}</div>
      ${r.winner ? `<div class="mut" style="margin-top:4px">Arrivée : n°${r.winner} gagnant ${r.picks[0]?.num === r.winner ? '<span class="ok">✔ trouvé</span>' : ""}</div>` : ""}
    </div>`).join("")).join("");
  app.querySelectorAll(".race").forEach(el => el.onclick = () => detail(el.dataset.id));
}

async function detail(id) {
  const app = $("#app");
  app.innerHTML = "Chargement…";
  const r = await j(`data/races/${id}.json`);
  if (!r) { app.innerHTML = '<div class="card">Course indisponible hors-ligne.</div>'; return; }
  const maxp = Math.max(...r.runners.map(x => x.p_win));
  app.innerHTML = `<button class="back" id="back">← Retour</button>
    <div class="card"><div class="big">${esc(r.name || id)}</div>
      <div class="mut">${esc(r.hippodrome)} · ${r.distance} m · ${LABEL[r.discipline]} · ${esc(r.going || "")} ${r.start_mode && r.start_mode !== "NA" ? "· " + r.start_mode.toLowerCase() : ""}</div>
      <div class="mut">Modèle ${esc(r.model.version)} · mélange GBM ${Math.round(r.model.gbm_alpha * 100)}%</div></div>` +
    r.runners.map(x => `<div class="card">
      <div class="row"><span class="num">${x.num}</span><b class="sp">${esc(x.name)}</b>
        ${x.role ? `<span class="pill ${x.role}">${x.role}</span>` : ""}
        ${x.finish_pos ? `<span class="${x.finish_pos <= 3 ? "ok" : "mut"}">${x.finish_pos}ᵉ</span>` : ""}</div>
      <div class="mut">${esc(x.jockey || "")} ${x.odds ? "· cote " + x.odds : ""}</div>
      <div class="row" style="margin-top:4px"><span>Confiance <b>${x.confidence.toFixed(0)}%</b></span><span class="sp"></span>
        <span class="mut">Vict. ${pct(x.p_win)} · Top3 ${pct(x.p_top3)}</span></div>
      <div class="bar"><i style="width:${(100 * x.p_win / maxp).toFixed(0)}%"></i></div>
      <div class="chips">${x.pros.map(p => `<span>+ ${esc(p)}</span>`).join("")}${x.cons.map(p => `<span class="neg">− ${esc(p)}</span>`).join("")}</div>
      ${x.post_mortem ? `<div class="mut">Analyse post-course : ${esc(x.post_mortem)}</div>` : ""}
    </div>`).join("") +
    (r.lines.length ? `<div class="card"><details><summary>Lignes & confrontations directes (${r.lines.length})</summary>
      ${r.lines.map(l => `<p class="mut">${esc(l.text)}</p>`).join("")}</details></div>` : "");
  $("#back").onclick = render;
  window.scrollTo(0, 0);
}

function bilan(app) {
  const s = state.stats;
  if (!s || !Object.keys(s.per_discipline).length) { app.innerHTML = '<div class="card">Le bilan apparaîtra après les premières arrivées.</div>'; return; }
  app.innerHTML = Object.entries(s.per_discipline).map(([d, m]) => `<div class="card"><b>${LABEL[d]}</b> <span class="mut">(${m.races} courses)</span>
    <table><tr><td>Gagnant n°1 du pronostic</td><td><b>${pct(m.winner_is_top1)}</b></td></tr>
    <tr><td>Gagnant dans nos 3 premiers</td><td><b>${pct(m.winner_in_top3)}</b></td></tr>
    <tr><td>Rang moyen du gagnant</td><td>${m.avg_winner_rank}</td></tr>
    <tr><td>Chevaux du top 3 retrouvés / course</td><td>${m.avg_top3_hits}</td></tr>
    <tr><td>Auto-corrections de poids</td><td>${m.updates}</td></tr>
    <tr><td>Part du Gradient Boosting</td><td>${Math.round(m.gbm_alpha * 100)}%</td></tr></table></div>`).join("") +
    `<div class="card"><b>Fiabilité de l'indice de confiance</b><div class="mut">Part réelle des chevaux classés dans les 3 premiers, par tranche d'indice.</div>
    <table>${s.calibration.map(c => `<tr><td>${c.bin}–${c.bin + 10}%</td><td>${pct(c.hit)} réel</td><td class="mut">${c.n} chevaux</td></tr>`).join("")}</table></div>` +
    learningCards() +
    `<div class="card"><b>Causes d'erreur détectées</b><table>${s.error_causes.map(e => `<tr><td>${esc(e.tags)}</td><td>${e.n}</td></tr>`).join("")}</table></div>`;
}

const TREND = {"amélioration": "📈 en amélioration", "stable": "➖ stable", "dégradation": "📉 en dégradation"};
const CAUSE = {FAUTE_ALLURE: "faute d'allure", MALCHANCE: "malchance (enfermé, gêné…)", CHUTE: "chute", INCIDENT_COURSE: "incident de course",
  TERRAIN: "terrain", TACTIQUE: "tactique de course", SURPRISE_NON_EXPLIQUEE: "surprise non expliquée", DECEPTION_NON_EXPLIQUEE: "déception non expliquée"};
const causeTxt = t => String(t || "").split(",").map(c => CAUSE[c] || c).join(" + ");
function learningCards() {
  const L = state.learning;
  if (!L || !Object.keys(L.disciplines || {}).length) return "";
  const ev = (L.events || []).slice(-3).map(e => `<p class="mut">⚠️ ${esc(e.date)} — ${esc(e.text)}</p>`).join("");
  return `<h2>Auto-apprentissage</h2>` + ev + Object.values(L.disciplines).map(d => `<div class="card">
    <div class="row"><b>${esc(d.label)}</b><span class="sp"></span><span class="mut">${d.races_scored} courses analysées</span></div>
    <div class="mut">Erreur récente ${d.logloss_recent ?? "—"} ${d.logloss_previous != null ? "(avant : " + d.logloss_previous + ")" : ""} ${d.trend ? " · " + TREND[d.trend] : ""}</div>
    <details><summary>Corrections appliquées (${d.corrections.length})</summary>${d.corrections.map(c => `<p class="mut">${esc(c.text)}</p>`).join("") || '<p class="mut">Aucune correction notable pour l\'instant.</p>'}</details>
    <details><summary>Causes d'erreur</summary>${d.error_causes.map(c => `<p class="mut">${c.n} × ${esc(causeTxt(c.tags))}</p>`).join("")}</details>
    <details><summary>Erreurs marquantes</summary>${d.notable_errors.map(e => `<p class="mut">${esc(e.date)} ${esc(e.hippodrome)} — <b>${esc(e.name)}</b> : pronostiqué ${e.pred_rank}ᵉ, arrivé ${e.actual_pos ?? "non classé"}ᵉ${e.tags ? " (" + esc(causeTxt(e.tags)) + ")" : ""}</p>`).join("") || '<p class="mut">—</p>'}</details>
  </div>`).join("");
}

if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js");
init();
