"use strict";
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const pct = x => (100 * x).toFixed(x < 0.1 ? 1 : 0) + "%";
const LABEL = {PLAT:"Plat", ATTELE:"Trot attelé", MONTE:"Trot monté", OBSTACLE:"Obstacle"};
let state = {tab: "REUNIONS", index: null, stats: null, learning: null};

async function j(path) {
  const ctl = new AbortController(), t = setTimeout(() => ctl.abort(), 15000);      // jamais d'attente infinie
  try { const r = await fetch(path, {cache: "no-cache", signal: ctl.signal}); if (!r.ok) throw 0; return await r.json(); }
  catch { return null; }
  finally { clearTimeout(t); }
}

// Remet l'appli à neuf : supprime le service worker et les caches, puis recharge (dépannage / ancienne version bloquée).
async function purgeAndReload() {
  try { for (const r of await navigator.serviceWorker.getRegistrations()) await r.unregister(); } catch {}
  try { for (const k of await caches.keys()) await caches.delete(k); } catch {}
  location.reload();
}
// ---- mémoire de l'écran : on revient exactement où l'on était (même après rechargement ou mise à jour de l'appli) ----
const UI_KEY = "turf-ui-v1";
let _busy = false, _busyT;
function saveUI() {
  if (_busy) return;                                   // pendant un chargement la page est courte : on ne mémorise pas un faux « haut de page »
  try { localStorage.setItem(UI_KEY, JSON.stringify({tab: state.tab, day: state.day, reunion: state.reunion, sort: state.sortMode, memDay: state.memDay,
    horse: state.horseView || null, ry: state.reunionY || 0, y: window.scrollY, ts: Date.now()})); } catch {}
}
function loadUI() {
  try { const u = JSON.parse(localStorage.getItem(UI_KEY) || "null"); return u && Date.now() - u.ts < 12 * 3600e3 ? u : null; } catch { return null; }
}
function restoreY() {
  const y = state.pendingY || 0; state.pendingY = null;
  window.scrollTo(0, y);
  let n = 0;                                           // la page peut encore grandir (images, tableaux) : on réessaie jusqu'à atteindre la position
  const t = setInterval(() => {
    if (Math.abs(window.scrollY - y) < 4 || ++n > 25 || _userScrolled) { clearInterval(t); _busy = false; clearTimeout(_busyT); if (n <= 25) saveUI(); return; }
    window.scrollTo(0, y);
  }, 120);
  _userScrolled = false;
}
let _userScrolled = false;
["touchstart", "wheel"].forEach(e => window.addEventListener(e, () => { _userScrolled = true; }, {passive: true}));
let _sv; window.addEventListener("scroll", () => { clearTimeout(_sv); _sv = setTimeout(saveUI, 300); }, {passive: true});
window.addEventListener("pagehide", saveUI);

function showError(err, retry) {
  console.error(err);
  $("#app").innerHTML = `<button class="back" id="back">← Retour</button><div class="card"><b>Oups, l'affichage a rencontré un problème.</b>
    <p class="mut">${esc(err && err.message || err)}</p>
    <button class="btn" id="retry">Réessayer</button> <button class="btn alt" id="purge">Mettre à jour l'application</button></div>`;
  $("#back").onclick = () => render();
  $("#retry").onclick = () => retry ? retry() : render();
  $("#purge").onclick = purgeAndReload;
}
window.addEventListener("error", e => { if ($("#app") && /^Chargement/.test($("#app").textContent.trim())) showError(e.error || e.message); });
window.addEventListener("unhandledrejection", e => { if ($("#app") && /^Chargement/.test($("#app").textContent.trim())) showError(e.reason); });
// heures toujours à l'heure de Paris (celle des courses), quel que soit le fuseau du téléphone
function hhmm(ts) { return ts ? new Date(ts).toLocaleTimeString("fr-FR", {hour: "2-digit", minute: "2-digit", timeZone: "Europe/Paris"}) : ""; }
// état des cotes d'une course : pronostic PROVISOIRE tant que toutes les cotes ne sont pas là ; sinon heure du dernier relevé
function oddsState(r, nRun) {
  if (!r || r.source === "ZETURF") return "";
  const done = r.winner || (r.runners || []).some(x => x.finish_pos);
  if (done) return "";
  const n = nRun ?? (r.runners ? r.runners.length : r.n) ?? 0, oc = r.odds_count || 0;
  const started = r.start_ts && Date.now() >= r.start_ts;
  if (oc < n) return `<div class="vsbox warn">⚠️ <b>Pronostic provisoire</b> : ${oc ? `cotes encore incomplètes (${oc}/${n})` : "calculé sans les cotes (pas encore publiées par le PMU)"}.`
    + (started ? "" : " Il est recalculé automatiquement à chaque relevé des cotes ; c'est la dernière version avant le départ qui est gardée dans la Mémoire.") + "</div>";
  if (!r.odds_at) return "";
  const age = (Date.now() - new Date(r.odds_at).getTime()) / 60000;
  const stale = !started && age > 75;
  return `<div class="mut">Cotes PMU relevées à <b>${hhmm(r.odds_at)}</b>${stale ? ` <span class="stale">· il y a ${age >= 120 ? Math.floor(age / 60) + " h " + String(Math.round(age % 60)).padStart(2, "0") : Math.round(age) + " min"} : vérifiez la cote sur le PMU avant de jouer</span>` : ""}</div>`;
}

// cotes ZEturf des courses hors PMU (relevées sur Canalturf) : affichage seul, notre pronostic n'en tient pas compte
function withZ(r) {
  const o = r && r.ze_odds && r.ze_odds.odds;
  if (o) (r.runners || []).forEach(x => { x.zodds = o[x.num] ?? null; });
  return r;
}
const coteZ = x => x.zodds ? `<span class="cote" title="cote ZEturf">cote ${cote(x.zodds)}</span>` : '<span class="mut">cote N/C</span>';
function zOddsBlock(r) {
  if (!r || (r.source !== "ZETURF" && !r.ze_odds)) return "";
  const done = (r.runners || []).some(x => x.finish_pos), started = done || (r.start_ts && Date.now() >= r.start_ts);
  const l = (r.runners || []).filter(x => x.zodds).sort((a, b) => a.zodds - b.zodds);
  if (!l.length) return started ? "" : '<div class="mut">Cotes ZEturf : pas encore disponibles pour cette course.</div>';
  const age = Math.round((Date.now() - new Date(r.ze_odds.at).getTime()) / 60000);
  const old = !started && age > 30 ? ` <span class="stale">· il y a ${age >= 60 ? Math.floor(age / 60) + " h " + String(age % 60).padStart(2, "0") : age + " min"}</span>` : "";
  return `<div class="vsbox zc"><b>Cotes ZEturf relevées à ${hhmm(r.ze_odds.at)}</b>${old}
    <div>${l.slice(0, 3).map((x, i) => `${i ? "" : "⭐ "}<span class="num">${x.num}</span> <span class="cote">${cote(x.zodds)}</span>`).join(" · ")}</div>
    <div class="mut">Source : Canalturf. Pour information : notre pronostic n'en tient pas compte.${started ? "" : " Elles peuvent beaucoup bouger juste avant le départ."}</div></div>`;
}

const parisToday = () => new Date().toLocaleDateString("en-CA", {timeZone: "Europe/Paris"});
const addDays = (iso, n) => { const d = new Date(iso + "T12:00:00Z"); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
const dayShort = d => new Date(d + "T12:00:00").toLocaleDateString("fr-FR", {weekday: "short", day: "numeric", month: "short"});
const dayRel = d => { const t = parisToday(); return d === t ? "Aujourd'hui" : d === addDays(t, 1) ? "Demain" : d === addDays(t, -1) ? "Hier" : ""; };
const dayLabel = d => (dayRel(d) ? dayRel(d) + " · " : "") + dayShort(d);
async function loadDay(day) {
  const ix = (day && await j(`data/index-${day}.json`)) || await j("data/index.json");
  state.index = ix; state.day = ix ? ix.date : null;
  const longD = ix ? new Date(ix.date + "T12:00:00").toLocaleDateString("fr-FR", {weekday: "long", day: "numeric", month: "long"}) : "";
  const noOdds = ix && !(ix.races || []).some(r => r.odds_count);
  $("#date").textContent = !ix ? "" : ix.date > parisToday() ? "Pronostics de demain (provisoires : sans les cotes) · " + longD
    : ix.date === parisToday() ? "Pronostics du jour" + (noOdds ? " (provisoires : cotes pas encore publiées)" : "") + " · " + longD : "Courses du " + longD;
  const ds = (state.days && state.days.days) || [];
  const hasTomorrow = ds.some(d => d > parisToday());
  $("#days").innerHTML = (ds.length > 1 ? "Jour : " + ds.slice().reverse().map(d => `<button class="${d === state.day ? "on" : ""}" data-day="${d}">${dayLabel(d)}</button>`).join("") : "")
    + (ds.length && !hasTomorrow ? '<span class="mut"> · Pronostics de demain : publiés ce soir à 21h</span>' : "");
  document.querySelectorAll("#days [data-day]").forEach(el => el.onclick = async () => { state.reunion = null; state.memDay = null; await loadDay(el.dataset.day); render(); });
}
// l'appli ouverte longtemps ne reste jamais figée sur d'anciennes courses : on vérifie périodiquement qu'une nouvelle publication n'existe pas
async function refreshIfNew() {
  const cur = state.index && state.index.generated, ix = await j("data/index.json");
  if (!ix || ix.generated === cur) return false;
  state.days = (await j("data/days.json")) || state.days; state.stats = (await j("data/stats.json")) || state.stats;
  state.learning = (await j("data/learning.json")) || state.learning; state.memory = null;
  Object.keys(raceCache).forEach(k => delete raceCache[k]);
  await loadDay(state.day && state.days && state.days.days.includes(state.day) ? state.day : ix.date);
  return true;
}
async function init() {
  state.days = await j("data/days.json");
  const u = loadUI();
  if (u) { state.tab = u.tab || "REUNIONS"; state.sortMode = u.sort; state.reunion = u.reunion; state.memDay = u.memDay; state.pendingY = u.y; }
  const ds = (state.days && state.days.days) || [];
  await loadDay(u && ds.includes(u.day) ? u.day : state.days && state.days.latest);
  if (u && u.reunion != null && !(state.index && state.index.races.some(r => String(r.reunion) === String(u.reunion)))) state.reunion = null;
  state.stats = await j("data/stats.json");
  state.learning = await j("data/learning.json");
  document.querySelectorAll("#tabs button").forEach(b => b.onclick = () => {
    document.querySelectorAll("#tabs button").forEach(x => x.classList.toggle("on", x === b));
    state.tab = b.dataset.d; state.reunion = null; state.memDay = null; state.pendingY = 0; render();
  });
  render();
  if (u && u.horse) {                                              // on rouvre la fiche cheval où l'on s'était arrêté
    state.reunionY = u.ry || 0; state.pendingY = u.y;
    const r = raceCache[u.horse.id] || (raceCache[u.horse.id] = await j(`data/races/${u.horse.id}.json`));
    if (r) horse(u.horse.id, u.horse.num);
  }
  // nouvelle publication : on met les données à jour SANS quitter l'écran en cours ni remonter en haut
  const soft = async () => { const inHorse = !!state.horseView, y = window.scrollY; if (await refreshIfNew() && !inHorse) { state.pendingY = y; render(); } };
  document.addEventListener("visibilitychange", () => { if (!document.hidden) soft().catch(() => {}); });
  setInterval(() => soft().catch(() => {}), 10 * 60 * 1000);
}

function render() {
  state.horseView = null;
  _busy = true; clearTimeout(_busyT); _busyT = setTimeout(() => { _busy = false; }, 8000);
  try { renderImpl(); } catch (e) { showError(e); }
  saveUI();
}
function renderImpl() {
  const app = $("#app");
  if (state.tab === "BILAN") return bilan(app);
  if (state.tab === "MEMOIRE") return memoire(app);
  if (!state.index) { app.innerHTML = '<div class="card">Aucune donnée pour le moment. Les pronostics sont générés chaque matin.</div>'; return; }
  return reunions(app);
}

// ------------------------------------------------------------------ helpers d'affichage (tolérants aux champs absents)
const TROT = ["ATTELE", "MONTE"];
const raceCache = {};
const openParts = new Set();                 // listes de partants ouvertes : elles le restent quand on trie ou qu'on revient d'une fiche cheval
const pl = (n, one, many) => `${n} ${n > 1 ? many : one}`;
const ordn = n => n == null ? "non classé" : n === 1 ? "1ᵉʳ" : n + "ᵉ";
const dfr = iso => { const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || ""); return m ? `${m[3]}/${m[2]}/${m[1].slice(2)}` : (iso || "?"); };
const dist = d => d ? Number(d).toLocaleString("fr-FR") + " m" : "";
const nf1 = v => Number(v).toFixed(1).replace(".", ",");
const trendIc = t => t === "down" ? ' <span class="ok" title="cote en baisse (soutenue)">↘</span>' : t === "up" ? ' <span class="ko" title="cote en hausse">↗</span>' : "";
const coteTd = x => x.odds ? `<b>${cote(x.odds)}</b>${trendIc(x.odds_trend)}` : x.zodds ? `<b>${cote(x.zodds)}</b>` : '<span class="mut" title="cote non communiquée pour l\'instant">N/C</span>';
const favTag = x => x.fav_rank === 1 ? ' <span class="fav" title="favori du marché">⭐ fav.</span>' : x.fav_rank && x.fav_rank <= 3 ? ` <span class="mut">${x.fav_rank}ᵉ fav.</span>` : "";
const cote = v => (v == null || !isFinite(v)) ? "" : (v >= 100 ? Math.round(v) : nf1(v));

function musicHtml(x) {
  const t = Array.isArray(x.music_tokens) && x.music_tokens.length ? x.music_tokens : String(x.music || "").match(/\(\d+\)|[0-9DATRdatr][amphscAMPHSC]/g) || [];
  if (!t.length) return '<span class="mut">Musique indisponible</span>';
  return `<div class="music">${t.map(k => {
    if (k[0] === "(") return `<span class="yr">${esc(k)}</span>`;
    const c = k[0].toUpperCase();
    const cls = c === "1" ? "m1" : (c === "2" || c === "3") ? "m23" : "DATR".includes(c) ? "mf" : "m0";
    return `<span class="mt ${cls}">${esc(k)}</span>`;
  }).join("")}</div>`;
}

const SHOE_SVG = dashed => `<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M6 20V10a6 6 0 0 1 12 0v10" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"${dashed ? ' stroke-dasharray="1 5"' : ""}/></svg>`;
const SHOES = {
  D4: ["shoe-d4", true, "D4", "Déferré des 4 pieds"],
  DA: ["shoe-da", true, "DA", "Antérieurs déferrés"],
  DP: ["shoe-dp", true, "DP", "Postérieurs déferrés"],
  P4: ["shoe-p", true, "P4", "Plaqué des 4"],
  PA: ["shoe-p", true, "PA", "Plaqué des antérieurs"],
  PP: ["shoe-p", true, "PP", "Plaqué des postérieurs"],
  DA_PP: ["shoe-da", true, "DA+PP", "Déferré des antérieurs, plaqué des postérieurs"],
  DP_PA: ["shoe-dp", true, "DP+PA", "Déferré des postérieurs, plaqué des antérieurs"],
  FERRE: ["shoe-f", false, "", "Ferré"]
};
function equipBadges(x, disc) {
  const out = [];
  if (TROT.includes(disc) && x.shoes) {
    const s = SHOES[x.shoes];
    if (s) out.push(`<span class="badge ${s[0]}" title="${esc(s[3])}">${SHOE_SVG(s[1])}${s[2] ? `<b>${s[2]}</b> ` : ""}${esc(s[3])}</span>`);
  }
  if (x.blinkers) out.push('<span class="badge b-eye" title="Œillères">👁 Œillères</span>');
  if (x.unraced) out.push('<span class="badge b-new">Inédit</span>');
  return out.join(" ");
}
const synHtml = x => x.synthese && x.synthese.text
  ? `<div class="syn ${x.synthese.tone > 0 ? "pos" : x.synthese.tone < 0 ? "neg" : ""}">💬 ${esc(x.synthese.text)}</div>` : "";
const SHOE_LBL = {FERRE: "ferré", D4: "déferré 4", DA: "déferré avant", DP: "déferré arrière", P4: "plaqué 4", PA: "plaqué avant",
  PP: "plaqué arrière", DA_PP: "déferré avant + plaqué arrière", DP_PA: "déferré arrière + plaqué avant"};
const shoeChange = x => {
  const c = x.shoe_change;
  if (!c) return "";
  const cls = c.kind === "DEFERRE" ? "chg-d" : c.kind === "REFERRE" ? "chg-f" : "chg-m";
  const from = c.from === "FERRE" && c.exact === false ? "ferré/plaqué" : (SHOE_LBL[c.from] || esc(c.from));
  return `<span class="badge chg ${cls}" title="Ferrure différente de la course précédente">🔄 ${from} → ${SHOE_LBL[c.to] || esc(c.to)}</span>`;
};
const trainerRuns = x => {
  const c = x.trainer_ctx, st = c && c.stats;
  const s = st && ((st.d365 && st.d365.runs) ? [st.d365, "12 mois"] : (st.d75 && st.d75.runs) ? [st.d75, "75 j"] : null);
  const nm = x.trainer || (c && c.name);
  return nm ? `<span class="mut"> · entr. ${esc(nm)}${s ? ` <b>${s[0].runs}</b> courses/${s[1]}` : ""}</span>` : "";
};
const shoeMini = (x, disc) => (TROT.includes(disc) && SHOES[x.shoes] && SHOES[x.shoes][1])
  ? `<span class="badge ${SHOES[x.shoes][0]} mini">${SHOE_SVG(true)}<b>${SHOES[x.shoes][2]}</b></span>` : "";

function trainerHtml(x) {
  const c = x.trainer_ctx;
  if (!x.trainer && !c) return '<div class="mut">Entraîneur non renseigné.</div>';
  const name = esc(x.trainer || (c && c.name) || "—");
  if (!c) return `<div><b>${name}</b></div><div class="mut">Statistiques indisponibles.</div>`;
  const st = (s, label, win) => {
    if (!s || !s.runs) return `<tr><td>${label}</td><td class="mut">pas de données</td></tr>`;
    const note = c.coverage_days != null && c.coverage_days < win ? ` <span class="mut">(sur ${c.coverage_days} j de notre base)</span>` : "";
    return `<tr><td>${label}</td><td><b>${s.wins}</b> vict. / ${s.runs} courses (${Math.round(100 * s.wins / s.runs)}%) · ${Math.round(100 * s.places / s.runs)}% placés${note}</td></tr>`;
  };
  const eng = [];
  if (c.meeting_horses != null) eng.push(`${pl(c.meeting_horses, "cheval", "chevaux")} dans la réunion`);
  if (c.today_horses != null) eng.push(`${pl(c.today_horses, "engagé", "engagés")} aujourd'hui`);
  if (c.today_runs != null && c.today_runs !== c.today_horses) eng.push(`${pl(c.today_runs, "course", "courses")} aujourd'hui`);
  const where = (c.today_races || []).length > 1 ? `<div class="mut">Courses du jour : ${c.today_races.map(esc).join(", ")}</div>` : "";
  return `<div><b>${name}</b></div>
    <table class="kv">${st(c.stats && c.stats.d365, "12 mois", 365)}${st(c.stats && c.stats.d75, "75 jours", 75)}</table>
    <div class="eng">${eng.map(e => `<span class="badge b-eng">${e}</span>`).join(" ")}</div>${where}`;
}

function oppLine(o, kind) {
  const word = kind === "beat" ? "Devant" : "Derrière";
  let edge = "";
  if (o.edge != null && isFinite(o.edge)) {
    const u = o.unit === "s" ? " s" : " L";
    edge = `<span class="${o.edge >= 0 ? "ok" : "ko"}"> · écart recalculé pour aujourd'hui ${o.edge >= 0 ? "+" : "−"}${nf1(Math.abs(o.edge))}${u}</span>`;
  }
  return `<div class="ln ${kind}"><b>${word} ${esc(o.name || "?")}</b> <span class="mut">(n°${o.num})</span>
    <div class="mut">le ${dfr(o.date)} · ${esc(o.hippodrome || "?")}${o.dist ? " · " + dist(o.dist) : ""} · ${ordn(o.place)} contre ${ordn(o.opp_place)}${edge}</div></div>`;
}
function chainLine(c, mine) {
  const A = mine === "x" ? `<b>${esc(c.a_name || "?")}</b> <span class="mut">(n°${c.a})</span>` : "<b>ce cheval</b>";
  const X = mine === "x" ? "<b>ce cheval</b>" : `<b>${esc(c.x_name || "?")}</b> <span class="mut">(n°${c.x})</span>`;
  const via = `<b>${esc(c.via || "?")}</b>${c.via_num ? ` <span class="mut">(n°${c.via_num})</span>` : ""}`;
  return `<div class="ln chain">${A} <span class="gt">›</span> ${via} <span class="gt">›</span> ${X}
    <div class="mut">${mine === "x" ? esc(c.a_name || "?") : "ce cheval"} devant ${esc(c.via || "?")} le ${dfr(c.d1)} (${esc(c.h1 || "?")}${c.dist1 ? ", " + dist(c.dist1) : ""})
    · ${esc(c.via || "?")} devant ${mine === "x" ? "ce cheval" : esc(c.x_name || "?")} le ${dfr(c.d2)} (${esc(c.h2 || "?")}${c.dist2 ? ", " + dist(c.dist2) : ""})</div></div>`;
}

// ------------------------------------------------------------------ vue course
// ------------------------------------------------------------------ méthode experte (bloc séparé, lecture seule)
const rt = x => x && x.n ? `${x.top3}/${x.n} dans les 3` : "jamais";
const lg = x => x.gap_L == null || x.gap_L === 0 ? "écart inconnu" : x.capped ? "plus de 6 L" : `${Math.abs(x.gap_L).toLocaleString("fr-FR")} L`;
const HIPPO = {ok: ["ok", "✔", "même hippodrome"], vincennes: ["ok", "✔", "Vincennes"], "équivalent": ["fav", "≈", "piste comparable"], aucune: ["ko", "✖", "aucune référence"]};
const sens = x => x.ahead ? '<span class="ok">devant</span>' : x.ahead === false ? '<span class="ko">derrière</span>' : '<span class="mut">partagé avec</span>';
function expertSynth(e) {
  const sy = e.synthesis;
  if (!sy) return "";
  const yes = v => v === null || v === undefined ? '<span class="mut">–</span>' : v ? '<span class="ok">✔</span>' : '<span class="ko">✖</span>';
  const hum = v => v > 0 ? '<span class="ok">▲</span>' : v < 0 ? '<span class="ko">▼</span>' : '<span class="mut">●</span>';
  const rows = sy.favorites.map(f => {
    const h = HIPPO[f.hippodrome] || HIPPO.aucune;
    return `<tr><td><span class="num">${f.num}</span> ${esc(f.name)}${f.odds ? ` <span class="cote">${cote(f.odds)}</span>` : ""}</td>
      <td>${yes(f.distance)}</td><td>${yes(f.surface)}</td><td><span class="${h[0]}" title="${h[2]}">${h[1]}</span></td><td>${hum(f.human)}</td>
      <td><span class="ok">${f.beat}</span>/<span class="ko">${f.lost}</span></td><td><b>${ordn(f.tournament_rank)}</b></td></tr>`;
  }).join("");
  // 5 chevaux affichés : le podium, puis les 2 mieux classés suivants du tournoi
  const inPod = new Set(sy.podium.map(x => x.num));
  const five = sy.podium.concat((e.ranking || []).filter(x => !x.excluded && !inPod.has(x.num))).slice(0, 5);
  const pod = five.map((x, i) => `<span class="pod p${i + 1}">${["🥇", "🥈", "🥉", "4ᵉ", "5ᵉ"][i]} <span class="num">${x.num}</span> ${esc(x.name)} <span class="mut">${pct(x.p)}</span></span>`).join("");
  return `<div class="synth"><b>Synthèse</b>
    <table class="synth-t"><tr><th>Favori</th><th title="distance ±300 m">Dist.</th><th title="même surface">Surf.</th><th title="hippodrome">Hipp.</th><th title="jockey / entraîneur">Hum.</th><th title="lignes gagnées / perdues">Lignes</th><th>Tournoi</th></tr>${rows}</table>
    <div class="podium">${pod}</div>${e.source === "market" ? '<div class="mut">Podium : parmi les favoris et ceux qui ressortent contre eux (lignes directes, indirectes, adversaires communs).</div>' : ""}</div>`;
}
// tous les chevaux qui ont battu le favori, avec leur rang dans le tournoi : toujours visibles
function expertChallengers(e) {
  const c = e.challengers, f = e.favorites[0];
  if (!c || !f) return "";
  const who = e.source === "model" ? "notre n°1" : e.source === "mine" ? "ton 1er favori" : "le favori";
  const grp = c.some(x => x.group_rank);                      // favoris saisis à la main : ancien affichage
  return `<div class="synth"><b>${grp ? "Tournoi entre ceux qui font mieux que" : "Ont battu"} ${who}</b> <span class="mut">(<span class="num">${f.num}</span> ${esc(f.name)})</span>
    ${c.length ? c.map(x => `<div class="pk"><b>${ordn(x.group_rank || x.rank)}</b> <span class="num">${x.num}</span> <b>${esc(x.name)}</b>${x.odds ? ` <span class="cote">${cote(x.odds)}</span>` : ""}
      <span class="mut">${x.line === "directe" ? "✔ l'a battu en direct" : x.line === "communs" ? "≈ meilleur face aux adversaires communs" : "↪ l'a battu indirectement"}${x.fav ? " · aussi favori" : ""} · ${x.duels_won}/${x.duels} duels contre tous les partants</span></div>`).join("")
      + (grp ? '<div class="mut">Classés par un tournoi entre eux ; le score de duels est contre tous les partants.</div>' : '<div class="mut">Classés selon leur place dans le tournoi, où chacun affronte tous les partants.</div>') : '<div class="mut">Aucun partant.</div>'}</div>`;
}
function expertBlock(r, full) {
  const e = r.expert;
  if (!e || e.error || !e.ranking) return "";
  const src = e.source === "mine" ? "analyse de TES favoris" : e.source === "model" ? r.source === "ZETURF" ? "nos 3 premiers servent de favoris" : "pas de cotes : nos 3 premiers servent de favoris" : `${e.favorites.length} favori${e.favorites.length > 1 ? "s" : ""} du marché`;
  let html = `<div class="vsbox exp"><b>🏇 Méthode experte <span class="mut">(${src})</span></b>`;
  if (full) html += e.favorites.map(f => {
    const h = HIPPO[f.reference.coherence] || HIPPO.aucune, R = f.reference;
    const ref = R.same_track.n ? R.same_track : R.vincennes && R.vincennes.n ? R.vincennes : R.equivalent;
    const ls = f.line_summary || {direct: [], indirect: []};
    const dl = ls.direct.slice(0, 6).map(x => `<div class="mut">• ${sens(x)} <span class="num">${x.vs}</span> ${esc(x.vs_name)} ${x.gap_L ? "de " : ""}${lg(x)} <span class="mut">(${x.gap_L ? "écart ramené à aujourd'hui · " : ""}${esc(x.last.date)} ${esc(x.last.hippodrome || "")} ${x.last.dist || ""} m${x.n > 1 ? ` · ${x.n} rencontres` : ""})</span></div>`).join("");
    const il = ls.indirect.slice(0, 4).map(x => `<div class="mut">• ${sens(x)} <span class="num">${x.vs}</span> ${esc(x.vs_name)} via ${esc(x.via || "?")} <span class="mut">(indirecte : sens seulement)</span></div>`).join("");
    return `<div class="pk">${e.source === "model" ? `Notre ${f.fav_rank}ᵉ` : `${f.fav_rank}ᵉ favori`} <span class="num">${f.num}</span> <b>${esc(f.name)}</b>${f.odds ? ` <span class="cote">${cote(f.odds)}</span>` : ""}
      <div class="mut"><b>Cohérence</b> : distance ±300 m ${R.checks.distance ? "✔" : "✖"} · surface ${R.checks.surface == null ? "inconnue" : R.checks.surface ? "✔" : "✖"} · <span class="${h[0]}">${h[2]}</span> · ${rt(ref)}${ref.best ? `, meilleure place ${ordn(ref.best)}` : ""}${f.warning ? ` · <span class="ko">${esc(f.warning)}</span>` : ""}</div>
      <div class="mut"><b>Humain</b> : avec ${esc(f.human.jockey || "?")} ${rt(f.human.tandem)} · jockey/entraîneur ${esc(f.human.trainer || "?")} (12 mois) ${rt(f.human.jockey_trainer)}${f.human.habit != null ? ` (${Math.round(100 * f.human.habit)}% des montes de l'écurie)` : ""} · jockey 90 j ${rt(f.human.jockey90)}</div>
      <div class="mut"><b>Lignes</b> : ${ls.direct.length || ls.indirect.length ? "" : "aucune ligne avec les autres partants"}</div>${dl}${il}
      <div class="mut"><b>Tournoi</b> : ${f.duels_won}/${f.duels} duels gagnés</div></div>`;
  }).join("") + `<details><summary>Classement complet du tournoi</summary>${e.ranking.map((x, i) => `<div class="mut">${i + 1}. <span class="num">${x.num}</span> ${esc(x.name)} · ${pct(x.p)}${x.fav ? " · favori" : ""}</div>`).join("")}</details>`;
  html += expertSynth(e) + expertChallengers(e);
  if (full) html += `<div class="mut" style="margin-top:4px">Bloc séparé : notre pronostic n'est pas modifié. Trot : écarts convertis en longueurs (≈ 0,18 s par longueur).</div>`;
  return html + "</div>";
}
// ligne des numéros visible quand le menu est fermé
const sumNums = (list, vide) => `<span class="nums">${list.length ? list.map(x => `<span class="num">${x.num}</span>`).join(" ") : `<span class="mut">${vide}</span>`}</span>`;
// ------------------------------------------------------------------ opportunités (bloc expérimental, lecture seule)
const SHOE_TXT = {FERRE: "ferré", DA: "déferré antérieurs", DP: "déferré postérieurs", D4: "déferré des 4", P4: "plaqué des 4",
  PA: "plaqué antérieurs", PP: "plaqué postérieurs", DA_PP: "déferré antérieurs + plaqué postérieurs", DP_PA: "déferré postérieurs + plaqué antérieurs"};
const VERD = {SUPERIEUR: ["ok", "meilleur"], INFERIEUR: ["ko", "moins bon"], EQUIVALENT: ["mut", "équivalent"], INSUFFISANT: ["mut", "trop peu de données"]};
function trigTxt(t) {
  const st = t.sign > 0 ? '<span class="ok">▲</span>' : t.sign < 0 ? '<span class="ko">▼</span>' : '<span class="mut">●</span>';
  if (t.type === "FERRURE") {
    const k = {PREMIER_DEFERRE: "1er déferrage", DEFERRE: "allégé", REFERRE: t.to === "FERRE" ? "referré" : "moins allégé"}[t.kind] || "ferrure modifiée";
    return `${st} ${k} (${esc(SHOE_TXT[t.from] || t.from)} → ${esc(SHOE_TXT[t.to] || t.to)}) · avec cette ferrure : ${t.top3_same}/${t.n_same} dans les 3, autrement : ${t.top3_other}/${t.n_other}`;
  }
  return `${st} nouveau ${esc(t.who)} : ${esc(t.to)} (avant ${esc(t.from)}) · ensemble : ${t.tandem.top3}/${t.tandem.n} dans les 3 · forme 90 j : ${t.form90.top3}/${t.form90.n}`;
}
// ------------------------------------------------------------------ outsiders (bloc séparé : taux MESURÉS, jamais promis)
const pc = x => x == null ? "?" : Math.round(x * 100) + " %";
function outsiderBlock(r) {
  const o = r.outsiders;
  if (!o || o.status !== "ok") return "";
  const bl = {"8-25": "cote 8 à 25", "25-50": "cote 25 à 50", "50+": "cote 50 et plus", "sans cote": "sans cote"};
  const baseOf = c => { const b = (o.base || {})[c.band]; return b && b.n ? `Référence (${bl[c.band]}) : sur ${b.n} chevaux de nos courses réelles, ${pc(b.placed_rate)} ont fini dans les 3 premiers et ${pc(b.win_rate)} ont gagné.` : ""; };
  if (!(o.candidates || []).length)
    return `<details class="vsbox out"><summary>💎 Outsiders${sumNums([], "aucun")}</summary><div class="mut">Aucun outsider ne réunit au moins ${o.min_score} signaux sur ${o.max_score} : mieux vaut ne pas en jouer ici.</div></details>`;
  const rows = o.candidates.map(c => {
    const m = c.measured || {};
    const meas = m.enough ? `<span class="ok">${pc(m.placed_rate)} placés</span> <span class="mut">(mesuré sur ${m.n} cas comparables, entre ${pc(m.lo)} et ${pc(m.hi)} · ${pc(m.win_rate)} gagnent)</span>`
      : `<span class="mut">échantillon trop petit pour mesurer (${m.n || 0} cas comparables)</span>`;
    return `<div class="pk"><span class="num">${c.num}</span> <b>${esc(c.name)}</b> ${c.odds ? `<span class="cote">${cote(c.odds)}</span>` : '<span class="mut">sans cote</span>'} <span class="pill OUTSIDER">${c.score}/${o.max_score} signaux</span>
      <div>${meas}</div><div class="mut">${baseOf(c)}</div><div class="mut">✔ ${c.signals.map(esc).join(" · ")}</div>${c.bonus.length ? `<div class="mut">➕ ${c.bonus.map(esc).join(" · ")}</div>` : ""}</div>`;
  }).join("");
  return `<details class="vsbox out"><summary>💎 Outsiders <span class="mut">(expérimental · sans plafond de cote)</span>${sumNums(o.candidates, "aucun")}</summary>${rows}
    <div class="mut">Aucun outsider n'est sûr : ces taux sont ceux réellement observés pour des chevaux comparables, pas une promesse. Plutôt à jouer placé.</div></details>`;
}
// ------------------------------------------------------------------ à surveiller (attelé) : information à part, n'entre pas dans le pronostic
function watchBlock(r) {
  const w = r.watch;
  if (!w || !["ok", "no_odds"].includes(w.status)) return "";
  const c = w.candidates || [];
  const rows = c.map(x => `<div class="pk"><span class="num">${x.num}</span> <b>${esc(x.name)}</b> <span class="cote">${cote(x.odds)}</span> <span class="mut">notre ${x.rank}ᵉ</span>
      <div class="mut">✔ ${x.signals.map(esc).join(" · ")}</div></div>`).join("");
  return `<details class="vsbox watch"><summary>👀 À surveiller ${sumNums(c, w.status === "no_odds" ? "en attente des cotes" : "aucun")}</summary>${rows}
    <div class="mut">Chevaux que nous classons 7ᵉ ou plus loin, mais cotés entre 8 et 25 et avec au moins 3 bons signaux. Dans notre test, ils finissent dans les 3 premiers environ 1 fois sur 4. Information à part : elle ne change pas notre pronostic.</div></details>`;
}
// ------------------------------------------------------------------ cheval + jockey sur cet hippodrome (case à part : n'entre pas dans le pronostic)
function trackBlock(r) {
  const c = r.combos;
  if (!c || c.status !== "ok" || !c.track) return "";
  const who = r.discipline === "ATTELE" ? "driver" : "jockey";
  const DEF = ["D4", "DA", "DP", "DA_PP", "DP_PA"];
  const pl = (n, w) => n + " " + w + (n > 1 ? "s" : "");
  const shoe = e => {
    const s = e.shoe;
    if (!s) return "";
    const def = DEF.includes(s.today), neuf = def && s.change && ["DEFERRE", "PREMIER_DEFERRE"].includes(s.change.kind);
    return `<div>🐴 ${def ? "<b>Déferré</b>" : "Pas déferré"} <span class="mut">(${esc(s.today_label)})</span>${neuf ? ' <b class="ok">· plus allégé que la dernière fois</b>' : ""}${e.priority ? ' <b class="ok">· ⭐ placé ici ferré, déferré aujourd\'hui</b>' : ""}${s.past_known === false ? '<span class="mut"> · ferrure de ses places ici : inconnue</span>' : ""}</div>`;
  };
  const rows = c.track.map(e => `<div class="pk"><span class="num">${e.num}</span> <b>${esc(e.name)}</b>${e.odds ? ` <span class="cote">${cote(e.odds)}</span>` : ""}${e.rank ? ` <span class="mut">notre ${e.rank}ᵉ</span>` : ""}
      <div>Avec ${esc(e.jockey || who)} ici : placé <b>${e.podiums} fois sur ${e.n}</b>, dont ${pl(e.wins, "victoire")}</div>${shoe(e)}
      ${e.n < 3 ? '<div class="mut">⚠️ Très peu de courses : à prendre avec prudence.</div>' : ""}</div>`).join("");
  return `<details class="vsbox cmb"><summary>⭐ Cheval + ${who} sur cet hippodrome ${sumNums(c.track, "aucun")}</summary>
    ${rows || `<div class="mut">Aucun partant n'a déjà été placé ici avec son ${who} du jour.</div>`}
    <div class="mut">Placé = dans les 3 premiers. Sur 3 ans. Au trot, un cheval placé ici seulement déferré et ferré aujourd\'hui n\'est pas listé. Information à part : elle ne change pas notre pronostic.</div></details>`;
}
// ------------------------------------------------------------------ repères cheval × jockey × entraîneur × hippodrome (info seulement : n'entre pas dans le pronostic)
function comboBlock(r) {
  const c = r.combos;
  if (!c || c.status !== "ok" || !((c.top3 || []).length || (c.duos || []).length)) return "";
  const dfr = d => d ? d.split("-").reverse().join("/") : "";
  const pl = (n, w) => n + " " + w + (n > 1 ? "s" : "");
  const who = r.discipline === "ATTELE" ? "driver" : "jockey";
  const DEF = ["D4", "DA", "DP", "DA_PP", "DP_PA"];
  const shoeLine = e => {
    const s = e.shoe;
    if (!s || !s.today) return r.discipline === "ATTELE" || r.discipline === "MONTE" ? '<div class="mut">Ferrure du jour : inconnue</div>' : "";
    const def = DEF.includes(s.today);
    const ch = s.change ? ({PREMIER_DEFERRE: " · 1er déferrage", DEFERRE: " · plus allégé que la dernière fois", REFERRE: " · referré par rapport à la dernière fois"}[s.change.kind] || " · ferrure modifiée") : "";
    const win = s.at_win_label ? ` · lors de sa victoire ici : ${esc(s.at_win_label)}${(s.at_win === s.today) ? " (identique)" : " (différent)"}` : " · ferrure lors de ses victoires : non disponible";
    return `<div class="mut">🐴 ${def ? "<b>Déferré</b>" : "Pas déferré"} aujourd'hui (${esc(s.today_label || s.today)})${ch}${win}</div>`;
  };
  const head = e => `<span class="num">${e.num}</span> <b>${esc(e.name)}</b>${e.odds ? ` <span class="cote">${cote(e.odds)}</span>` : ""}${e.rank ? ` <span class="mut">notre ${e.rank}ᵉ</span>` : ""}`;
  const tr = e => e.trainer_here ? `<div class="mut">Avec l'entraîneur ${esc(e.trainer || "")} ici : ${pl(e.trainer_here.wins, "victoire")} sur ${pl(e.trainer_here.n, "course")}</div>` : "";
  const top = (c.top3 || []).map(e => {
    const j = e.jockey_here, h = e.any_jockey_here;
    return `<div class="pk">${head(e)}
      <div>🏆 ${pl(j.wins, "victoire")} sur ${pl(j.n, "course")} ici avec ${esc(e.jockey || who)}${j.last_win ? ` <span class="mut">(dernière le ${dfr(j.last_win)}${j.last_win_dist ? ", " + j.last_win_dist + " m" : ""}${j.wins_same_dist ? " · même distance qu'aujourd'hui" : ""})</span>` : ""}</div>
      ${tr(e)}${h && h.wins > j.wins ? `<div class="mut">Tous ${who}s confondus ici : ${pl(h.wins, "victoire")} sur ${pl(h.n, "course")}</div>` : ""}${shoeLine(e)}</div>`;
  }).join("");
  const P = v => (v * 100).toFixed(0) + " %";
  const rate = (lbl, r) => `${lbl} : <b>${pl(r.n, "course")}</b> · victoires ${r.wins} = <b>${P(r.win_rate)}</b> <span class="mut">(lissé ${P(r.win_smooth)} · normal ${P(r.win_expected)})</span><br>placés ${r.podiums} = <b>${P(r.pod_rate)}</b> <span class="mut">(lissé ${P(r.pod_smooth)} · normal ${P(r.pod_expected)})</span>`;
  const duo = (c.duos || []).map(e => `<div class="pk">${head(e)}
      <div class="mut">${esc(e.trainer || "")} (entraîneur) × ${esc(e.jockey || "")}</div>
      <div>${rate("Ensemble", e.all)}</div>${e.here ? `<div>${rate("À " + esc(r.hippodrome || "cet hippodrome"), e.here)}</div>` : ""}
      ${e.all.n < 10 ? '<div class="mut">⚠️ Peu de courses ensemble : à prendre avec prudence.</div>' : ""}</div>`).join("");
  return `<details class="vsbox cmb"><summary>🏇 Déjà gagné ici avec le ${who} du jour ${sumNums(c.top3 || [], "aucun")}</summary>
    ${top || '<div class="mut">Aucun partant n\'a déjà gagné à ' + esc(r.hippodrome || "cet hippodrome") + " avec son " + who + " du jour.</div>"}
    <hr><b>🤝 Statistiques entraîneur × jockey du jour <span class="mut">(duos placés au moins 45 % du temps · 5 au plus)</span></b>
    ${duo || '<div class="mut">Aucun duo entraîneur × jockey placé au moins 45 % du temps dans cette course.</div>'}
    <div class="mut">Lissé = tient compte du nombre de courses (peu de courses : ramené vers le taux normal). Normal = ce que ferait un partant moyen de ces courses. Pourcentages historiques du duo, pas une probabilité de gagner aujourd'hui.</div>
    <div class="mut">Repères historiques sur 3 ans (courses antérieures seulement) : ils n'entrent pas dans notre pronostic.</div></details>`;
}
// « À retenir » : les lignes (a battu la référence, en direct ou en indirect), puis, sous leur propre étiquette,
// les chevaux jugés meilleurs qu'elle sur les adversaires communs (affichage seul : aucun calcul ne change)
function retainBlock(r, all, fl) {
  if (!fl) return "";
  // TOUS les partants qui ont battu la référence : en direct d'abord, puis en indirect, chaque groupe dans l'ordre de notre classement
  const beat = x => ({BEAT_DIRECT: 1, BEAT_INDIRECT: 2})[((fl.by_num || {})[String(x.num)] || {}).status];
  const lineTop = all.filter(x => beat(x) && !x.non_partant).sort((a, b) => beat(a) - beat(b) || (a.rank || 99) - (b.rank || 99)).map(x => x.num);
  const lines = lineTop.map(n => {
    const x = all.find(h => h.num === n), v = (fl.by_num || {})[String(n)];
    return x && v ? `<div class="pk"><span class="num">${n}</span> <b>${esc(x.name)}</b> ${vsChip(x, fl)}${vsDetail({...v, direct: (v.direct || []).slice(0, 1), indirect: (v.indirect || []).slice(0, 1)}, fl)}</div>` : "";
  }).join("");
  const o = r.opportunities, sameRef = o && !o.error && o.ref && o.ref.num === fl.ref_num;
  const better = !sameRef ? "" : Object.values(o.cross || {})
    .filter(c => c.verdict === "SUPERIEUR" && !lineTop.includes(c.num) && all.some(h => h.num === c.num && !h.non_partant))
    .sort((a, b) => b.score - a.score).slice(0, 3)
    .map(c => `<div class="pk"><span class="num">${c.num}</span> <b>${esc(c.name)}</b> <span class="vs ok">meilleur face aux adversaires communs</span>
      <div class="mut">${c.n_common} adversaires communs${(c.examples || []).length ? " : " + c.examples.map(e => esc(e.opp)).join(", ") : ""}${c.estimated_share > 0 ? " · en partie estimé" : ""}</div></div>`).join("");
  return !lines && !better ? "" : `<div class="vsbox"><b>À retenir ${fl.ref_kind === "model" ? "face à notre n°1" : "face au favori"}</b>${lines}${better}</div>`;
}
// Courses hors PMU (pas de cotes) : on indique jusqu'à trois favoris (1er, 2e, 3e), gardés sur ce téléphone. Chacun reçoit la
// part moyenne de victoires de son rang (mesurée sur 2 725 courses avec cotes au 23/12/2026), les autres se partagent le reste
// selon le modèle ; puis même mélange modèle × marché que le moteur (engine.py). Rien n'est envoyé ni ajouté au bilan.
const FAV_WIN = [0.307, 0.19, 0.144];
const memFav = {};
const myFavs = id => { if (id in memFav) return memFav[id]; try { const v = JSON.parse(localStorage.getItem("mesFavoris:" + id)); return Array.isArray(v) ? v : []; } catch (e) { return []; } };
function saveMyFavs(id, v) { memFav[id] = v; try { localStorage.setItem("mesFavoris:" + id, JSON.stringify(v)); } catch (e) {} }
const partantsOf = r => (r.runners || []).filter(x => !x.non_partant).sort((a, b) => a.num - b.num);
function withMyFav(r, favs) {
  const xs = partantsOf(r), a = (r.model || {}).market_alpha ?? 1;
  const fs = favs.filter(n => xs.some(x => x.num === n)).slice(0, 3);
  if (xs.length < 4 || !fs.length) return null;
  const sm = xs.reduce((u, x) => u + x.p_win, 0), m = xs.map(x => x.p_win / sm);
  const given = fs.reduce((u, n, i) => u + FAV_WIN[i], 0), rest = xs.reduce((u, x, i) => u + (fs.includes(x.num) ? 0 : m[i]), 0);
  let p = xs.map((x, i) => { const k = fs.indexOf(x.num), q = k >= 0 ? FAV_WIN[k] : (1 - given) * m[i] / rest;
    return Math.pow(m[i] + 1e-9, a) * Math.pow(q + 1e-9, 1 - a); });
  const sp = p.reduce((u, v) => u + v, 0); p = p.map(v => v / sp);
  // chance d'être dans les 3 premiers (calcul exact du même modèle que le moteur)
  // 2 places payées (moins de 8 inscrits au programme, calculé par le moteur) : on s'arrête aux 2 premiers. Au trot, mêmes exposants de prudence que le moteur.
  const [ea, eb] = (r.model || {}).place_exp || [1, 1];
  const q = p.map(v => v ** ea), s = p.map(v => v ** eb), sq = q.reduce((u, v) => u + v, 0), ss = s.reduce((u, v) => u + v, 0);
  const t3 = p.slice();
  p.forEach((pi, i) => p.forEach((pj, j) => {
    if (i === j) return;
    const two = pi * q[j] / (sq - q[i]);
    t3[j] += two;
    if (xs[0].places === 2) return;
    p.forEach((pk, k) => { if (k !== i && k !== j) t3[k] += two * s[k] / Math.max(1e-12, ss - s[i] - s[j]); });
  }));
  return xs.map((x, i) => ({num: x.num, name: x.name, p: p[i],
    confidence: Math.min(95, 100 * t3[i] * (0.55 + 0.45 * Math.min(1, (x.quality ?? 0) / 0.8)))})).sort((u, v) => v.p - u.p);
}
function myFavResult(r, favs) {
  const res = withMyFav(r, favs);
  if (!res) return "";
  return `<b>Pronostic avec tes favoris (${favs.join(" · ")})</b>${res.slice(0, 6).map((x, i) => `<div class="pk"><span class="mut">${i + 1}.</span> <span class="num">${x.num}</span> <b>${esc(x.name)}</b>${favs.includes(x.num) ? " ⭐" : ""} <span class="mut">${x.confidence.toFixed(0)}%</span></div>`).join("")}`;
}
const placeTxt = x => x.places === 2 ? `Placé (2 premiers) ${pct(x.p_place || 0)}` : `Top3 ${pct(x.p_place ?? x.p_top3 ?? 0)}`;
const favLabel = (n, favs) => favs.includes(n) ? `${n} (fav. ${favs.indexOf(n) + 1})` : `${n}`;
// analyse de TES favoris (courses étrangères) : même tournoi que la méthode experte, rejoué sur le téléphone
function myFavAnalysis(r, favs) {
  const c = r.expert_choice;
  if (!c || !favs.length) return null;
  const logit = p => Math.log(Math.min(Math.max(p, 1e-4), 1 - 1e-4) / (1 - Math.min(Math.max(p, 1e-4), 1 - 1e-4)));
  const sig = x => 1 / (1 + Math.exp(-x));
  const gone = new Set((r.runners || []).filter(x => x.non_partant).map(x => x.num));
  const nums = Object.keys(c.horses).map(Number).filter(n => !gone.has(n)).sort((x, y) => x - y);
  const picked = favs.filter(n => nums.includes(n));
  if (!picked.length) return null;
  const pair = (a, b) => {
    const k = c.pairs[`${Math.min(a, b)}-${Math.max(a, b)}`], flip = a > b;
    return {p: flip ? 1 - k.p : k.p, line_p: k.line_p == null ? null : flip ? 1 - k.line_p : k.line_p, source: k.source, evidence: flip ? k.evidence.map(e => ({...e, edge_L: e.edge_L == null ? e.edge_L : -e.edge_L})) : k.evidence};
  };
  // comme sur le serveur : tes favoris ET tous ceux qui ont battu le 1er affrontent chacun tous les partants
  const won = Object.fromEntries(Object.entries((c.beaten_by || {})[picked[0]] || {}).filter(([n]) => nums.includes(Number(n))));
  const heads = [...picked, ...Object.keys(won).map(Number).filter(n => !picked.includes(n))];
  const side = (up, down) => up > down ? true : up < down ? false : null;
  const duels = [], played = new Set(), detail = {};
  for (const a of heads) {
    detail[a] = [];
    for (const b of nums) {
      if (b === a) continue;
      const key = `${Math.min(a, b)}-${Math.max(a, b)}`, d = pair(a, b);
      const p = sig(logit(d.p) + 2 * (c.horses[a].bonus - (heads.includes(b) ? c.horses[b].bonus : 0)));
      if (!played.has(key)) { played.add(key); duels.push([a, b, p]); }
      detail[a].push({vs: b, vs_name: c.horses[b].name, p, source: d.source, line_p: d.line_p, evidence: d.evidence});
    }
  }
  const linesOf = a => {
    const direct = detail[a].filter(d => d.source === "directe").map(d => {
      const ev = d.evidence, gaps = ev.map(e => e.edge_L).filter(v => v != null);
      const up = ev.filter(e => e.winner === a).length, g = gaps.length ? Math.round(10 * gaps.reduce((s, v) => s + v, 0) / gaps.length) / 10 : null;
      return {vs: d.vs, vs_name: d.vs_name, gap_L: g == null ? null : Math.max(-c.cap, Math.min(c.cap, g)), capped: g != null && Math.abs(g) > c.cap,
              ahead: g ? g > 0 : side(up, ev.length - up), n: ev.length, last: ev[0]};
    });
    const indirect = detail[a].filter(d => d.source === "indirecte").map(d => ({vs: d.vs, vs_name: d.vs_name, ahead: side(d.line_p, 0.5), via: d.evidence[0] && d.evidence[0].via}));
    const both = [...direct, ...indirect];
    return {direct, indirect, beat: both.filter(x => x.ahead === true).length, lost: both.filter(x => x.ahead === false).length};
  };
  const wins = a => ({duels_won: detail[a].filter(d => d.p > 0.5).length, duels: detail[a].length});
  const info = picked.map((a, i) => {
    const h = c.horses[a], hs = h.human.score;
    return {num: a, name: h.name, odds: null, fav_rank: i + 1, warning: h.reference.has_reference ? null : "aucune référence comparable",
            reference: h.reference, human: h.human, ...wins(a), human_level: hs > 0.03 ? 1 : hs < -0.03 ? -1 : 0, line_summary: linesOf(a)};
  });
  let pi = Object.fromEntries(nums.map(n => [n, Math.max(c.horses[n].model, 1e-3)]));
  for (let it = 0; it < 200; it++) {
    const next = {};
    for (const n of nums) {
      let wins = c.prior * c.horses[n].model * nums.length, den = c.prior * nums.length;
      for (const [i, j, p] of duels) {
        if (n === i) { wins += p; den += 1 / (pi[i] + pi[j]); }
        else if (n === j) { wins += 1 - p; den += 1 / (pi[i] + pi[j]); }
      }
      next[n] = Math.max(wins / den, 1e-6);
    }
    const s = Object.values(next).reduce((x, y) => x + y, 0);
    pi = Object.fromEntries(nums.map(n => [n, next[n] / s]));
  }
  const order = [...nums].sort((x, y) => pi[y] - pi[x]);
  const row = n => ({num: n, name: c.horses[n].name, p: pi[n], fav: picked.includes(n)});
  const challengers = order.filter(n => won[n]).map(n => ({num: n, name: c.horses[n].name, odds: null, line: won[n], fav: picked.includes(n), rank: order.indexOf(n) + 1, p: pi[n], ...wins(n)}));
  return {source: "mine", favorites: info, challengers, ranking: order.map(row), top3: order.slice(0, 3),
          synthesis: {favorites: info.map(f => ({num: f.num, name: f.name, fav_rank: f.fav_rank, odds: null, distance: f.reference.checks.distance,
            surface: f.reference.checks.surface, hippodrome: f.reference.coherence, human: f.human_level, beat: f.line_summary.beat,
            lost: f.line_summary.lost, duels_won: f.duels_won, duels: f.duels, tournament_rank: order.indexOf(f.num) + 1, p: pi[f.num]})),
            podium: order.slice(0, 3).map(row)}};
}
function myFavExpert(r, favs) {
  const e = myFavAnalysis(r, favs);
  return e ? expertBlock({...r, expert: e}, true) : "";
}
function myFavBlock(r) {
  if (r.source !== "ZETURF" || r.status === "SETTLED" || partantsOf(r).some(x => x.finish_pos)) return "";
  const favs = myFavs(r.race_id);
  return `<div class="vsbox mesc" data-race="${esc(r.race_id)}">
    <details><summary>⭐ Ajouter les favoris <span class="mut">(course étrangère)</span></summary>
    <div class="seg">${partantsOf(r).map(x => `<button type="button" class="${favs.includes(x.num) ? "on" : ""}" data-fav="${x.num}" style="min-width:42px">${favLabel(x.num, favs)}</button>`).join("")}</div>
    <div class="mut">Touche les numéros dans l'ordre : 1er favori, puis 2e, puis 3e. Touche à nouveau pour enlever. Les autres blocs et le bilan restent calculés sans eux.</div></details><div class="res">${myFavResult(r, favs)}</div><div class="ana">${myFavExpert(r, favs)}</div></div>`;
}
function bindMyFav(app, races) {
  app.querySelectorAll(".mesc").forEach(box => {
    const r = races.find(x => x && String(x.race_id) === box.dataset.race);
    if (!r) return;
    box.querySelectorAll("[data-fav]").forEach(el => el.onclick = () => {
      const n = Number(el.dataset.fav), old = myFavs(r.race_id);
      const favs = old.includes(n) ? old.filter(v => v !== n) : old.length < 3 ? [...old, n] : old;
      saveMyFavs(r.race_id, favs);
      box.querySelectorAll("[data-fav]").forEach(o => { const v = Number(o.dataset.fav); o.classList.toggle("on", favs.includes(v)); o.textContent = favLabel(v, favs); });
      box.querySelector(".res").innerHTML = myFavResult(r, favs);
      box.querySelector(".ana").innerHTML = myFavExpert(r, favs);
    });
  });
}
function oppBlock(r, full) {
  const o = r.opportunities;
  if (!o || o.error || !o.vulnerability) return "";
  const v = o.vulnerability, cls = v.level === "vulnérable" ? "ko" : v.level === "solide" ? "ok" : "fav";
  const nm = n => { const x = (r.runners || []).find(h => h.num === n); return x ? esc(x.name) : ""; };
  const opps = (o.opportunities || []).map(p => `<div class="pk"><span class="num">${p.num}</span> <b>${esc(p.name)}</b>${p.odds ? ` <span class="cote">${cote(p.odds)}</span>` : ""}${p.value_adj ? ` <span class="mut">valeur ${p.value_adj.toFixed(2)}</span>` : ""}
      <div class="mut">${p.reasons.map(esc).join(" · ")}</div></div>`).join("");
  let html = `<details class="vsbox opp"><summary>🎯 Opportunités <span class="mut">(expérimental)</span>${sumNums(o.opportunities || [], "aucune")}</summary>
    <div>${o.ref.kind === "market" ? "Favori" : "Notre n°1"} <span class="num">${o.ref.num}</span> <b>${esc(o.ref.name || "")}</b> : <span class="vs ${cls}">${esc(v.level)} · ${v.index}/100</span></div>
    ${v.reasons.length ? `<div class="mut">${v.reasons.map(esc).join(" · ")}</div>` : ""}
    <div class="mut">Course : risque ${esc(o.profile.level)}${Object.keys(o.profile.parts || {}).length ? " (" + Object.keys(o.profile.parts).map(k => k.replace("_", " ")).join(", ") + ")" : ""}</div>
    ${opps || `<div class="mut">${v.index < 35 ? "Favori solide : pas d'opportunité signalée." : "Aucun poursuivant ne réunit assez de signaux et de valeur."}</div>`}`;
  if (full) {
    const cr = Object.values(o.cross || {}).filter(c => c.n_common > 0);
    html += cr.length ? `<details><summary>Comparaison par adversaires communs</summary>${cr.map(c => {
      const [k, t] = VERD[c.verdict] || ["mut", c.verdict];
      return `<div class="pk"><span class="num">${c.num}</span> <b>${esc(c.name)}</b> <span class="vs ${k}">${t}</span>
        <span class="mut">${c.score > 0 ? "+" : ""}${c.score} ${esc(c.unit)} vs fav. · ${c.n_common} adversaire(s) commun(s)${c.estimated_share > 0 ? " · en partie estimé" : ""}</span>
        ${(c.examples || []).map(e => `<div class="mut">• ${esc(e.opp)} : ${e.delta > 0 ? "+" : ""}${e.delta} ${esc(c.unit)} (${esc(e.c_race.date)} ${esc(e.c_race.hippodrome || "")} / fav. ${esc(e.f_race.date)} ${esc(e.f_race.hippodrome || "")})</div>`).join("")}</div>`;
    }).join("")}</details>` : "";
    const tg = Object.entries(o.triggers || {}).map(([n, ts]) => [n, ts.filter(t => t.sign !== 0)]).filter(([, ts]) => ts.length);
    html += tg.length ? `<details><summary>Changements de ferrure / ${r.discipline === "ATTELE" ? "driver" : "jockey"}</summary>${tg.map(([n, ts]) =>
      `<div class="pk"><span class="num">${n}</span> <b>${nm(Number(n))}</b>${ts.map(t => `<div class="mut">${trigTxt(t)}</div>`).join("")}</div>`).join("")}</details>` : "";
    html += `<div class="mut" style="margin-top:4px">Lecture seule : ce bloc ne change ni nos probabilités ni notre pronostic. Pondérations fixées à la main, pas encore vérifiées sur les résultats.</div>`;
  }
  return html + "</details>";
}
async function detail(id) {
  try { await detailImpl(id); } catch (e) { showError(e, () => detail(id)); }
}
async function detailImpl(id) {
  const app = $("#app");
  app.innerHTML = "Chargement…";
  const r = raceCache[id] || await j(`data/races/${id}.json`);
  if (!r) { if (await refreshIfNew().catch(() => false)) { render(); return; } app.innerHTML = '<button class="back" id="back">← Retour</button><div class="card">Course indisponible (réseau ?). <button class="btn" id="retry">Réessayer</button></div>'; $("#back").onclick = render; $("#retry").onclick = () => detail(id); return; }
  raceCache[id] = withZ(r);
  const runners = r.runners || [];
  const maxp = Math.max(0.0001, ...runners.map(x => (x.p_pub ?? x.p_win) || 0));
  app.innerHTML = `<button class="back" id="back">← Retour</button>
    <div class="card"><div class="big">${esc(r.name || id)}</div>
      <div class="mut">${esc(r.hippodrome)} · ${dist(r.distance)} · ${LABEL[r.discipline] || ""} · ${esc(r.going || "")} ${r.start_mode && r.start_mode !== "NA" ? "· " + esc(r.start_mode.toLowerCase()) : ""}</div>
      <div class="mut">Départ ${hhmm(r.start_ts)} · Modèle ${esc(r.model && r.model.version)} · ${esc((r.model && r.model.mode) || "")} (GBM ${Math.round(((r.model && r.model.gbm_alpha) || 0) * 100)}%)</div>
      ${oddsState(r)}${zOddsBlock(r)}
      ${r.discipline === "PLAT" ? `<div class="mut">Lignes (plat) : uniquement les courses courues à ${esc(r.hippodrome)}.</div>` : ""}
      ${(r.long_absent || []).length ? `<div class="mut">⚠️ Longue absence (plus de 90 jours), classés normalement : ${r.long_absent.map(x => `n°${x.num} ${esc(x.name)} (${x.days} j)`).join(", ")}</div>` : ""}
      <div class="mut">Touchez un cheval pour voir sa musique, son entraîneur et ses lignes.</div></div>` + (expertBlock(r, true) ? `<div class="card">${expertBlock(r, true)}</div>` : "") + (trackBlock(r) ? `<div class="card">${trackBlock(r)}</div>` : "") + (oppBlock(r, true) ? `<div class="card">${oppBlock(r, true)}</div>` : "") + (watchBlock(r) ? `<div class="card">${watchBlock(r)}</div>` : "") + (outsiderBlock(r) ? `<div class="card">${outsiderBlock(r)}</div>` : "") + (comboBlock(r) ? `<div class="card">${comboBlock(r)}</div>` : "") +
    runners.map(x => `<div class="card runner" data-num="${x.num}" role="button" tabindex="0">
      <div class="row"><span class="num">${x.num}</span><b class="sp">${esc(x.name)}</b> ${shoeMini(x, r.discipline)}
        ${x.role ? `<span class="pill ${x.role}">${x.role}</span>` : ""}
        ${x.finish_pos ? `<span class="${x.finish_pos <= 3 ? "ok" : "mut"}">${x.finish_pos}ᵉ</span>` : ""}<span class="chev">›</span></div>
      <div class="mut">${esc(x.jockey || "")}${trainerRuns(x)} ${x.odds ? `<span class="cote">cote ${cote(x.odds)}</span>${trendIc(x.odds_trend)}` : coteZ(x)}${favTag(x)}</div>
      <div class="row" style="margin-top:4px"><span>Confiance <b>${(x.confidence || 0).toFixed(0)}%</b></span><span class="sp"></span>
        <span class="mut">Vict. ${pct((x.p_pub ?? x.p_win) || 0)} · ${placeTxt(x)}</span></div>
      <div class="bar"><i style="width:${(100 * ((x.p_pub ?? x.p_win) || 0) / maxp).toFixed(0)}%"></i></div>
      ${x.shoe_change ? `<div>${shoeChange(x)}</div>` : ""}
      ${synHtml(x)}
      <div class="chips">${(x.pros || []).map(p => `<span>+ ${esc(p)}</span>`).join("")}${(x.cons || []).map(p => `<span class="neg">− ${esc(p)}</span>`).join("")}</div>
      ${x.post_mortem ? `<div class="mut">Analyse post-course : ${esc(x.post_mortem)}</div>` : ""}
    </div>`).join("");
  $("#back").onclick = render;
  app.querySelectorAll(".runner").forEach(el => {
    const open = () => horse(id, Number(el.dataset.num));
    el.onclick = open; el.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } };
  });
  restoreY();
}

// ------------------------------------------------------------------ vue cheval
function horse(id, num) {
  state.horseView = {id, num};
  saveUI();
  try { horseImpl(id, num); } catch (e) { showError(e, () => horse(id, num)); }
}
function horseImpl(id, num) {
  const r = raceCache[id], app = $("#app");
  const x = r && (r.runners || []).find(h => h.num === num);
  if (!x) { detail(id); return; }
  const L = (r.lines_by_horse || {})[String(num)];
  const disc = r.discipline;
  const facts = [];
  if (x.age) facts.push(`${x.age} ans${x.sex ? " · " + esc(String(x.sex).toLowerCase()) : ""}`);
  if (x.nb_races != null) facts.push(`${x.nb_races} courses${x.nb_wins != null ? ", " + x.nb_wins + " victoires" : ""}`);
  if (x.weight) facts.push(`${nf1(x.weight)} kg`);
  if (x.handicap_value) facts.push(`valeur ${nf1(x.handicap_value)}`);
  if (x.draw && !TROT.includes(disc)) facts.push(`corde ${x.draw}`);
  if (x.extra_dist) facts.push(`recul ${x.extra_dist} m`);

  let direct = '<div class="card mut">Lignes indisponibles pour cette course.</div>', indirect = direct;
  if (L) {
    const beat = L.beat || [], lost = L.lost || [];
    direct = `<div class="card"><div class="lh ok">✅ Battus <span class="mut">— bat ${pl(L.beat_count || 0, "partant", "partants")}${L.field ? " sur " + L.field : ""}</span></div>
      ${beat.length ? beat.map(o => oppLine(o, "beat")).join("") : '<div class="mut">Aucun des autres partants n\'a été battu en confrontation directe.</div>'}</div>
      <div class="card"><div class="lh ko">❌ Battu par <span class="mut">— ${pl(L.lost_count || 0, "partant", "partants")}</span></div>
      ${lost.length ? lost.map(o => oppLine(o, "lost")).join("") : '<div class="mut">Jamais battu par un des autres partants en confrontation directe.</div>'}</div>`;
    const up = L.indirect_up || [], down = L.indirect_down || [];
    indirect = `<div class="card"><div class="lh ko">⬆ Meilleurs que lui, indirectement <span class="mut">— A › B › ce cheval</span></div>
      ${up.length ? up.map(c => chainLine(c, "x")).join("") : '<div class="mut">Aucune chaîne indirecte trouvée.</div>'}</div>
      <div class="card"><div class="lh ok">⬇ Moins bons que lui, indirectement <span class="mut">— ce cheval › B › X</span></div>
      ${down.length ? down.map(c => chainLine(c, "a")).join("") : '<div class="mut">Aucune chaîne indirecte trouvée.</div>'}</div>`;
  }
  const FL = r.fav_lines;
  const favCard = !FL ? "" : `<h2>Face ${FL.ref_kind === "model" ? "à notre n°1" : "au favori"} <span class="mut">(${FL.ref_num} ${esc(FL.ref_name || "")})</span></h2>
    <div class="card">${x.num === FL.ref_num ? "<b>C'est " + (FL.ref_kind === "model" ? "notre n°1" : "le favori du marché") + ".</b>" : vsChip(x, FL, r) + vsDetail((FL.by_num || {})[String(x.num)], FL)}</div>`;
  const maxp = Math.max(0.0001, ...(r.runners || []).map(h => (h.p_pub ?? h.p_win) || 0));
  app.innerHTML = `<button class="back" id="back">← ${esc(r.name || "Course")}</button>
    <div class="card"><div class="row"><span class="num">${x.num}</span><b class="big sp">${esc(x.name)}</b>
      ${x.role ? `<span class="pill ${x.role}">${x.role}</span>` : ""}${x.finish_pos ? `<span class="${x.finish_pos <= 3 ? "ok" : "mut"}">${x.finish_pos}ᵉ</span>` : ""}</div>
      <div class="mut">${esc(x.jockey || "")} ${x.odds ? `<span class="cote">cote ${cote(x.odds)}</span>${trendIc(x.odds_trend)}` : coteZ(x)}${favTag(x)}</div>
      ${synHtml(x)}${x.shoe_change ? `<div>${shoeChange(x)}</div>` : ""}
      <div class="row" style="margin-top:6px"><span>Confiance <b>${(x.confidence || 0).toFixed(0)}%</b></span><span class="sp"></span>
        <span class="mut">Vict. ${pct((x.p_pub ?? x.p_win) || 0)} · ${placeTxt(x)}</span></div>
      <div class="bar"><i style="width:${(100 * ((x.p_pub ?? x.p_win) || 0) / maxp).toFixed(0)}%"></i></div>
      <div class="chips">${(x.pros || []).map(p => `<span>+ ${esc(p)}</span>`).join("")}${(x.cons || []).map(p => `<span class="neg">− ${esc(p)}</span>`).join("")}</div>
      ${x.post_mortem ? `<div class="mut">Analyse post-course : ${esc(x.post_mortem)}</div>` : ""}</div>
    ${favCard}
    <h2>Musique</h2><div class="card">${musicHtml(x)}<div class="mut" style="margin-top:6px">${facts.join(" · ")}</div></div>
    <h2>Équipement</h2><div class="card">${equipBadges(x, disc) || '<span class="mut">Aucun équipement particulier renseigné.</span>'}</div>
    <h2>Entraîneur & engagements</h2><div class="card">${trainerHtml(x)}</div>
    <h2>Lignes directes</h2>${direct}
    <h2>Lignes indirectes</h2>${indirect}`;
  $("#back").onclick = () => {
    state.horseView = null;
    if (state.reunion != null) { state.pendingY = state.reunionY || 0; render(); } else detail(id);   // retour à la réunion, à la même place
  };
  restoreY();
}

function bilan(app) {
  const s = state.stats;
  if (!s || !Object.keys(s.per_discipline).length) { app.innerHTML = '<div class="card">Les statistiques de réussite apparaîtront après les premières courses pronostiquées puis terminées (uniquement de vrais pronostics).</div>' + learningCards(); return; }
  app.innerHTML = '<div class="mut" style="margin:6px 4px">Depuis le 22 décembre 2026, ces statistiques ne comptent que les courses françaises (les courses antérieures restent comptées telles quelles).</div>' + Object.entries(s.per_discipline).map(([d, m]) => `<div class="card"><b>${LABEL[d]}</b> <span class="mut">(${m.races} courses)</span>
    <table><tr><td>Gagnant n°1 du pronostic</td><td><b>${pct(m.winner_is_top1)}</b></td></tr>
    <tr><td>Gagnant dans nos 3 premiers</td><td><b>${pct(m.winner_in_top3)}</b></td></tr>
    <tr><td>Rang moyen du gagnant</td><td>${m.avg_winner_rank}</td></tr>
    <tr><td>Chevaux du top 3 retrouvés / course</td><td>${m.avg_top3_hits}</td></tr>
    <tr><td>Auto-corrections de poids</td><td>${m.updates}</td></tr>
    <tr><td>Part du Gradient Boosting</td><td>${Math.round(m.gbm_alpha * 100)}%</td></tr></table></div>`).join("") +
    `<div class="card"><b>Fiabilité de l'indice de confiance</b><div class="mut">Part réelle des chevaux placés (2 premiers sous 8 partants, sinon 3), par tranche d'indice.</div>
    <table>${s.calibration.map(c => `<tr><td>${c.bin}–${c.bin + 10}%</td><td>${pct(c.hit)} réel</td><td class="mut">${c.n} chevaux</td></tr>`).join("")}</table></div>` +
    learningCards() +
    `<div class="card"><b>Causes d'erreur détectées</b><table>${s.error_causes.map(e => `<tr><td>${esc(e.tags)}</td><td>${e.n}</td></tr>`).join("")}</table></div>`;
}

// ------------------------------------------------------------------ réunions : tous les partants, cotes comprises
async function reunions(app) {
  if (!state.index) { app.innerHTML = '<div class="card">Aucune donnée pour le moment.</div>'; return; }
  if (state.reunion != null) return reunionDetail(app, state.reunion);
  const by = {};
  state.index.races.forEach(r => (by[r.reunion] ||= {h: r.hippodrome, rs: []}).rs.push(r));
  app.innerHTML = Object.entries(by).map(([k, g]) => `<div class="card race" data-r="${esc(k)}" role="button" tabindex="0">
    <div class="row"><b>R${esc(k)} · ${esc(g.h)}</b>${g.rs[0].source === "ZETURF" ? ' <span class="vs mut">hors PMU</span>' : ""}<span class="sp"></span><span class="chev">›</span></div>
    <div class="mut">${pl(g.rs.length, "course", "courses")} · ${[...new Set(g.rs.map(r => LABEL[r.discipline]))].join(", ")} · ${g.rs.reduce((a, r) => a + (r.n || 0), 0)} partants${g.rs.some(r => r.winner) ? ` · ${g.rs.filter(r => r.winner).length}/${g.rs.length} terminées` : ""}</div>${g.rs[0].source !== "ZETURF" && g.rs.some(r => !r.winner && (r.odds_count || 0) < (r.n || 0)) ? `<div class="stale">⚠️ Pronostics provisoires : ${g.rs.some(r => r.odds_count) ? "cotes pas encore toutes publiées" : "sans les cotes (pas encore publiées)"}</div>` : ""}</div>`).join("");
  app.querySelectorAll("[data-r]").forEach(el => el.onclick = () => { state.listY = window.scrollY; state.reunion = el.dataset.r; state.pendingY = 0; render(); });
  restoreY();
}
// positions face au favori (lignes directes / indirectes / aucune ligne)
const refWord = fl => fl && fl.ref_kind === "model" ? "notre n°1" : "le favori";
// « Aucune ligne » ne vaut qu'avec la référence : on dit à côté quels AUTRES partants ce cheval a rencontrés en direct
function metOthers(x, r) {
  const L = ((r && r.lines_by_horse) || {})[String(x.num)];
  if (!L) return "";
  const gone = new Set((r.runners || []).filter(h => h.non_partant).map(h => h.num));
  const nums = (full, list) => (full || [...new Set((list || []).map(o => o.num))]).filter(n => !gone.has(n)).sort((a, b) => a - b);
  const up = nums(L.beat_nums, L.beat), down = nums(L.lost_nums, L.lost);
  const les = a => a.length === 1 ? `le ${a[0]}` : `les ${a.slice(0, -1).join(", ")} et ${a[a.length - 1]}`;
  const part = (a, label, cls) => a.length ? `<span class="${cls}">${label} ${les(a)}</span>` : "";
  const txt = [part(up.filter(n => !down.includes(n)), "a battu", "ok"), part(down.filter(n => !up.includes(n)), "battu par", "ko"),
               part(up.filter(n => down.includes(n)), "victoires partagées avec", "")].filter(Boolean).join(" · ");
  return txt ? `<div class="mut">Autres partants : ${txt}</div>` : "";
}
function vsChip(x, fl, r) {
  const w = refWord(fl);
  const t = {BEAT_DIRECT: [`✔ a battu ${w}`, "ok"], BEAT_INDIRECT: [`↪ a battu ${w} indirectement`, "ok"], LOST_DIRECT: [`✘ battu par ${w}`, "ko"],
             LOST_INDIRECT: [`✘ battu par ${w} indirectement`, "ko"], MET: [`≈ déjà croisé ${w} (ordre inconnu)`, "mut"],
             NO_DATA: ["Historique incomplet", "mut"], NONE: [`Aucune ligne avec ${w}`, "mut"], REF: [fl && fl.ref_kind === "model" ? "réf. : notre n°1" : "⭐ favori", "fav"]}[x.vs_fav];
  return t ? `<div><span class="vs ${t[1]}">${t[0]}</span></div>${x.vs_fav === "NONE" ? metOthers(x, r) : ""}` : "";
}
function vsDetail(v, fl) {
  if (!v) return '<div class="mut">Données de lignes indisponibles.</div>';
  const w = refWord(fl);
  if (v.status === "NONE") return `<div class="mut"><b>Aucune ligne</b> : ce cheval n'a jamais couru contre ${w}, ni directement, ni via un adversaire commun.</div>`;
  if (v.status === "NO_DATA") {
    const who = (v.no_hist || []).length === 2 ? `ni ce cheval ni ${w}` : (v.no_hist || []).includes("ref") ? w : "ce cheval";
    return `<div class="mut"><b>Historique incomplet</b> : nous n'avons aucune course passée pour ${who}. Impossible de dire s'ils se sont déjà croisés.</div>`;
  }
  if (v.status === "MET") {
    const pos = (p, c) => p ? `${p}ᵉ` : ({DQ: "disq.", ARRET: "arrêté", TOMBE: "tombé"}[c] || "non classé");
    return `<div class="mut"><b>Déjà croisés</b>, mais l'ordre d'arrivée entre eux n'est pas connu :</div>` + (v.met || []).map(m =>
      `<div class="mut">• ${esc(m.date || "")} · ${esc(m.hippodrome || "")}${m.dist ? " · " + m.dist + " m" : ""} : ce cheval ${pos(m.place, m.code)}, ${w} ${pos(m.opp_place, m.opp_code)}</div>`).join("");
  }
  const dir = v.status === "BEAT_DIRECT" ? "beat" : "lost";
  return (v.direct || []).map(o => oppLine(o, dir)).join("") + (v.indirect || []).map(c => chainLine(c, v.status === "BEAT_INDIRECT" ? "a" : "x")).join("");
}
// raisons du pronostic, visibles sans ouvrir la fiche : points forts (vert) et points faibles (rouge)
const why = x => (x.pros || []).length || (x.cons || []).length
  ? `<div class="why">${(x.pros || []).length ? `<span class="ok">+ ${(x.pros || []).map(esc).join(" · ")}</span>` : ""}${(x.cons || []).length ? ` <span class="neg">− ${(x.cons || []).map(esc).join(" · ")}</span>` : ""}</div>` : "";
// historique de « Notre pronostic » : une ligne par calcul fait avant le départ (le plus récent en haut)
const historyBlock = r => !(r.pick_history || []).length ? ""
  : `<details class="vsbox"><summary>🕘 Historique de notre pronostic <span class="mut">(${r.pick_history.length})</span></summary>${[...r.pick_history].reverse().map(h =>
      `<div class="pk"><span class="mut">${new Date(h.at).toLocaleTimeString("fr-FR", {hour: "2-digit", minute: "2-digit", timeZone: "Europe/Paris"})}</span> ${h.picks.map(p => `<span class="num">${p.num}</span> ${esc(p.name || "")}`).join(" · ")}</div>`).join("")}
    <div class="mut">Heure du calcul (Paris) ; il apparaît sur le site quelques minutes après. Aucun calcul fait après le départ n'est ajouté.</div></details>`;
const SORTS = {num: "N°", rank: "Pronostic", odds: "Cote"};
async function reunionDetail(app, k) {
  const list = state.index.races.filter(r => String(r.reunion) === String(k));
  app.innerHTML = "Chargement…";
  let full = await Promise.all(list.map(async r => raceCache[r.race_id] || (raceCache[r.race_id] = await j(`data/races/${r.race_id}.json`))));
  if (list.length && full.every(r => !r)) {                       // fichiers introuvables : l'écran date d'avant une nouvelle publication -> on se resynchronise
    delete raceCache[list[0].race_id];
    if (await refreshIfNew().catch(() => false)) { state.reunion = null; return render(); }
  }
  full = full.map(r => withZ(r) || null);
  const sm = state.sortMode || "num";
  const cmp = {num: (a, b) => a.num - b.num, rank: (a, b) => (a.rank || 99) - (b.rank || 99), odds: (a, b) => (a.odds || a.zodds || 9999) - (b.odds || b.zodds || 9999)}[sm];
  app.innerHTML = `<button class="back" id="back">← Réunions</button><h2>R${esc(k)} · ${esc(list[0]?.hippodrome || "")}</h2>
    <div class="seg">Trier les partants par : ${Object.entries(SORTS).map(([m, l]) => `<button class="${m === sm ? "on" : ""}" data-sort="${m}">${l}</button>`).join("")}</div>` +
    (full.some(r => r && (r.runners || []).some(x => x.odds)) ? '<div class="mut" style="margin:4px 2px">Cotes PMU relevées plusieurs fois par jour (heure du dernier relevé sur chaque course) · ⭐ favori du marché · ↘ cote en baisse, ↗ en hausse · N/C = pas encore publiée.</div>'
      : list[0]?.source === "ZETURF" ? "" : '<div class="card mut">Les cotes du PMU ne sont pas encore publiées pour cette réunion : les pronostics ci-dessous sont <b>provisoires</b> (calculés sans les cotes). Ils sont recalculés automatiquement dès leur publication, plusieurs fois le jour de la course. N/C = non communiquée.</div>') +
    list.map((m, i) => {
      const r = full[i];
      if (!r) return `<div class="card"><b>C${m.course} ${esc(m.name || "")}</b><div class="mut">Détail indisponible.</div></div>`;
      const all = r.runners || [], rs = [...all].sort(cmp), fl = r.fav_lines;
      const top = [...all].sort((a, b) => (a.rank || 99) - (b.rank || 99)).slice(0, 3);
      const pick = top.map((x, n) => `<div class="pk"><span class="mut">${n + 1}.</span> <span class="num">${x.num}</span> <b>${esc(x.name)}</b>${x.role ? ` <span class="pill ${x.role}">${x.role}</span>` : ""}
        <span class="mut">${(x.confidence || 0).toFixed(0)}%</span>${x.odds || x.zodds ? ` <span class="cote">${cote(x.odds || x.zodds)}</span>` : ""}${x.finish_pos ? ` <span class="${x.finish_pos <= 3 ? "ok" : "mut"}">→ ${ordn(x.finish_pos)}</span>` : ""}${why(x)}</div>`).join("");
      const done = all.filter(x => x.finish_pos).sort((a, b) => a.finish_pos - b.finish_pos);
      const top3n = top.map(t => t.num);
      const arrBlock = !done.length ? "" : `<div class="vsbox arr"><b>🏁 Arrivée</b>${done.slice(0, 5).map(x => `<div class="pk">${ordn(x.finish_pos)} <span class="num">${x.num}</span> <b>${esc(x.name)}</b>${x.odds || x.zodds ? ` <span class="cote">${cote(x.odds || x.zodds)}</span>` : ""}${x.finish_pos <= 3 && top3n.includes(x.num) ? ' <span class="ok">✔ dans notre top 3</span>' : ""}</div>`).join("")}
        <div class="mut">${done[0] && top[0] && done[0].num === top[0].num ? '<span class="ok">✔ notre n°1 a gagné</span>' : done[0] && top3n.includes(done[0].num) ? "le gagnant était dans notre top 3" : "le gagnant n'était pas dans notre top 3"}</div></div>`;
      const refLine = !fl ? "" : fl.ref_kind === "market"
        ? `<div class="mut">⭐ Favori du marché : <span class="num">${fl.ref_num}</span> <b>${esc(fl.ref_name || "")}</b> <span class="cote">${cote(fl.ref_odds)}</span></div>`
        : `<div class="mut">${r.source === "ZETURF" ? "Lignes" : "Cotes pas encore publiées : lignes"} calculées face à notre n°1, <span class="num">${fl.ref_num}</span> <b>${esc(fl.ref_name || "")}</b>.</div>`;
      const tops = retainBlock(r, all, fl);
      return `<div class="card"><div class="row"><b>C${r.course}</b><span class="sp">${esc(r.name || "")}</span><span class="mut">${hhmm(r.start_ts)}</span>${done.length ? ' <span class="vs ok">terminée</span>' : ""}</div>
        <div class="mut">${dist(r.distance)} · ${LABEL[r.discipline] || ""} · ${esc(r.going || "")} · ${all.length} partants</div>
        ${oddsState(r)}
        ${r.source === "ZETURF" ? '<div class="vsbox warn">Course hors PMU (programme ZEturf) : <b>pronostic indicatif</b> (musique, poids, corde, âge, et lignes quand les chevaux se sont déjà croisés dans nos arrivées recueillies). Historique encore court : « Aucune ligne » signifie ici qu\'on ne les a pas vus ensemble.</div>' : ""}
        ${zOddsBlock(r)}
        ${arrBlock}
        <div class="vsbox"><b>Notre pronostic${r.source === "ZETURF" ? " (indicatif)" : ""}</b>${pick}</div>${historyBlock(r)}${myFavBlock(r)}${refLine}${tops}${expertBlock(r, false)}${trackBlock(r)}${oppBlock(r, false)}${watchBlock(r)}${outsiderBlock(r)}${comboBlock(r)}
        <details class="vsbox parts" data-parts="${esc(r.race_id)}"${openParts.has(String(r.race_id)) ? " open" : ""}><summary>📋 Les partants <span class="mut">(${all.length}) · nos 5 premiers :</span>${sumNums(all.filter(x => x.rank).sort((a, b) => a.rank - b.rank).slice(0, 5), "pas encore de pronostic")}</summary>
        <table class="partants"><tr><th>N°</th><th>Cheval · jockey · musique</th><th>Cote</th><th>Conf.</th></tr>
        ${rs.map(x => `<tr class="rrow" data-id="${esc(r.race_id)}" data-num="${x.num}"><td><span class="num">${x.num}</span></td>
          <td><b>${esc(x.name)}</b>${favTag(x)} ${shoeMini(x, r.discipline)}${x.role ? ` <span class="pill ${x.role}">${x.role}</span>` : ""}<div class="mut">${esc(x.jockey || "")}</div>${vsChip(x, fl, r)}${why(x)}${x.shoe_change ? `<div>${shoeChange(x)}</div>` : ""}${synHtml(x)}<div class="mut mus">${esc(x.music || "")}</div></td>
          <td class="cote">${coteTd(x)}</td><td>${(x.confidence || 0).toFixed(0)}%<div class="mut">${x.rank ? x.rank + "ᵉ" : ""}</div></td></tr>`).join("")}</table></details></div>`;
    }).join("");
  $("#back").onclick = () => { state.reunion = null; state.pendingY = state.listY || 0; render(); };
  bindMyFav(app, full);
  app.querySelectorAll("[data-sort]").forEach(el => el.onclick = () => { state.sortMode = el.dataset.sort; state.pendingY = window.scrollY; render(); });
  app.querySelectorAll("details[data-parts]").forEach(el => el.ontoggle = () => { el.open ? openParts.add(el.dataset.parts) : openParts.delete(el.dataset.parts); });
  app.querySelectorAll("tr.rrow").forEach(el => el.onclick = () => { state.reunionY = window.scrollY; horse(el.dataset.id, Number(el.dataset.num)); });
  restoreY();
}

// ------------------------------------------------------------------ mémoire : pronostics passés vs arrivées
async function memoire(app) {
  if (state.memDay) return memoireDay(app, state.memDay);
  app.innerHTML = "Chargement…";
  const m = state.memory || (state.memory = await j("data/memory/index.json"));
  if (!m || !m.days || !m.days.length) { app.innerHTML = '<div class="card">La mémoire est vide pour l\'instant : elle conserve chaque pronostic donné avant la course avec l\'arrivée réelle. Les premiers apparaîtront dès les premières courses terminées (dès ce soir pour les pronostics d\'aujourd\'hui).</div>'; return; }
  const T = m.days.reduce((a, d) => ({n: a.n + d.races, w: a.w + d.winner_top1, t: a.t + d.winner_top3}), {n: 0, w: 0, t: 0});
  app.innerHTML = `<div class="card"><b>Mémoire</b><div class="mut">${m.days.length} jour${m.days.length > 1 ? "s" : ""} · ${T.n} courses · gagnant en tête de nos pronostics : <b>${pct(T.w / T.n)}</b> · dans nos 3 premiers : <b>${pct(T.t / T.n)}</b></div>
    <div class="mut">Uniquement de vrais pronostics, donnés avant la course : la dernière version affichée avant le départ, non-partants retirés (à partir du 15/12 ; avant, la version du matin).</div></div>` +
    m.days.map(d => `<div class="card race" data-d="${d.date}" role="button" tabindex="0"><div class="row"><b>${new Date(d.date).toLocaleDateString("fr-FR", {weekday: "long", day: "numeric", month: "long"})}</b><span class="sp"></span><span class="chev">›</span></div>
      <div class="mut">${d.races} courses · gagnant n°1 : ${d.winner_top1} · gagnant dans le top 3 : ${d.winner_top3} · ${(d.top3_hits / d.races).toFixed(1)} chevaux du top 3 retrouvés / course</div></div>`).join("");
  app.querySelectorAll("[data-d]").forEach(el => el.onclick = () => { state.memDay = el.dataset.d; render(); });
}
async function memoireDay(app, date) {
  app.innerHTML = "Chargement…";
  const d = await j(`data/memory/${date}.json`);
  const back = () => { state.memDay = null; render(); };
  if (!d) { app.innerHTML = '<button class="back" id="back">← Mémoire</button><div class="card">Jour indisponible (réseau ?).</div>'; $("#back").onclick = back; return; }
  app.innerHTML = `<button class="back" id="back">← Mémoire</button><h2>${new Date(date).toLocaleDateString("fr-FR", {weekday: "long", day: "numeric", month: "long", year: "numeric"})}</h2>` +
    d.races.map(r => `<div class="card"><div class="row"><b>R${r.reunion}C${r.course} · ${esc(r.hippodrome)}</b><span class="sp"></span>
      <span class="${r.winner_found ? "ok" : r.winner_in_top3 ? "mut" : "ko"}">${r.winner_found ? "✔ gagnant trouvé" : r.winner_in_top3 ? "gagnant dans le top 3" : "✘ gagnant raté"}</span></div>
      <div class="mut">${esc(r.name || "")} · ${LABEL[r.discipline] || ""} · ${dist(r.distance)}</div>
      <div style="margin-top:6px"><b>Notre pronostic</b><br>${r.picks.map(p => `<span class="num">${p.num}</span> ${esc(p.name || "")} ${p.role ? `<span class="pill ${p.role}">${p.role}</span>` : ""}
        <span class="mut">${p.confidence}%</span>${p.odds ? ` <span class="cote">${cote(p.odds)}</span>` : ""} <span class="${p.finish_pos && p.finish_pos <= 3 ? "ok" : "mut"}">→ ${ordn(p.finish_pos)}</span>`).join("<br>")}</div>
      <div style="margin-top:6px"><b>Arrivée</b><br>${r.arrival.map(a => `${ordn(a.pos)} <span class="num">${a.num}</span> ${esc(a.name || "")}${a.odds ? ` <span class="cote">${cote(a.odds)}</span>` : ""}`).join("<br>")}</div></div>`).join("");
  $("#back").onclick = back;
  restoreY();
}

const TREND = {"amélioration": "📈 en amélioration", "stable": "➖ stable", "dégradation": "📉 en dégradation"};
const CAUSE = {FAUTE_ALLURE: "faute d'allure", MALCHANCE: "malchance (enfermé, gêné…)", CHUTE: "chute", INCIDENT_COURSE: "incident de course",
  TERRAIN: "terrain", TACTIQUE: "tactique de course", SURPRISE_NON_EXPLIQUEE: "surprise non expliquée", DECEPTION_NON_EXPLIQUEE: "déception non expliquée"};
const causeTxt = t => String(t || "").split(",").map(c => CAUSE[c] || c).join(" + ");
function learningCards() {
  const L = state.learning;
  if (!L || !Object.keys(L.disciplines || {}).length) return "";
  const ev = (L.events || []).slice(-3).map(e => `<p class="mut">⚠️ ${esc(e.date)} — ${esc(e.text)}</p>`).join("");
  return `<h2>${L.fige ? "Réglages figés" : "Auto-apprentissage"}</h2>` + (L.fige ? '<p class="mut">Le modèle ne modifie plus ses règles de lui-même. Tout changement est testé à part, puis validé à la main.</p>' : "") + ev + Object.values(L.disciplines).map(d => `<div class="card">
    <div class="row"><b>${esc(d.label)}</b><span class="sp"></span></div>
    <details><summary>${L.fige ? "Écarts avec les réglages de départ" : "Corrections appliquées"} (${d.corrections.length})</summary>${d.corrections.map(c => `<p class="mut">${esc(c.text)}</p>`).join("") || '<p class="mut">Aucune correction notable pour l\'instant.</p>'}</details>
    <details><summary>Causes d'erreur</summary>${d.error_causes.map(c => `<p class="mut">${c.n} × ${esc(causeTxt(c.tags))}</p>`).join("")}</details>
  </div>`).join("");
}

if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js");
init();
