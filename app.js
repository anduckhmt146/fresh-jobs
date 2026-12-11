const REGIONS = [
  { key: "vn", label: "🇻🇳 Vietnam" },
  { key: "sg", label: "🇸🇬 Singapore" },
  { key: "au", label: "🇦🇺 Australia, NSW" },
  { key: "ie", label: "🇮🇪 Ireland" },
  { key: "uk", label: "🇬🇧 London" },
  { key: "dk", label: "🇩🇰 Denmark" },
  { key: "nl", label: "🇳🇱 Netherlands" },
  { key: "de", label: "🇩🇪 Germany" },
  { key: "jp", label: "🇯🇵 Japan" },
  { key: "all", label: "All" },
];
const SERVER_FILTERS = ["f_E", "f_JT", "f_WT"];
const $ = (id) => document.getElementById(id);
const ids = () => REGIONS.filter((r) => r.key !== "all").map((r) => r.key);
const label = (k) => REGIONS.find((r) => r.key === k).label;
let current = "vn";
let data = {};
let loading = false;

/* theme */
const root = document.documentElement;
root.dataset.theme = localStorage.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
$("theme").onclick = () => {
  root.dataset.theme = localStorage.theme = root.dataset.theme === "dark" ? "light" : "dark";
};

/* tabs */
const tabs = $("tabs");
REGIONS.forEach((r) => {
  const b = document.createElement("button");
  b.type = "button"; b.dataset.key = r.key;
  b.onclick = () => { current = r.key; markTabs(); render(); load(); };
  tabs.appendChild(b);
});
function markTabs() {
  [...tabs.children].forEach((b) => {
    const k = b.dataset.key;
    b.classList.toggle("active", k === current);
    b.replaceChildren(label(k));
    const n = k === "all" ? null : data[k]?.length;
    if (n != null) {
      const s = document.createElement("span");
      s.className = "count"; s.textContent = n;
      b.appendChild(s);
    }
  });
}

/* data */
function query(region) {
  const p = new URLSearchParams({ region, limit: $("limit").value, keywords: $("keywords").value.trim() });
  SERVER_FILTERS.forEach((id) => $(id).value && p.set(id, $(id).value));
  if ($("f_AL").checked) p.set("f_AL", "true");
  return p;
}
async function fetchRegion(region) {
  const res = await fetch("/api/jobs?" + query(region));
  const j = await res.json();
  if (!res.ok) throw new Error(j.error || res.statusText);
  data[region] = j.jobs;
  markTabs();
}
async function load() {
  if (loading) return;
  loading = true;
  setStatus("");
  const keys = current === "all" ? ids() : [current];
  try {
    for (const k of keys) {
      if (data[k]) continue;
      render();
      await fetchRegion(k);
      render();
    }
  } catch (e) {
    loading = false;
    render();
    setStatus(e.message, true);
    return;
  }
  loading = false;
  render();
}
function setStatus(msg, err) { const s = $("status"); s.textContent = msg; s.className = err ? "error" : ""; }

/* render */
function render() {
  const q = $("local").value.trim().toLowerCase();
  const keys = current === "all" ? ids() : [current];
  const list = $("list");
  list.replaceChildren();
  let total = 0;
  for (const k of keys) {
    const jobs = (data[k] || []).filter((j) => !q || `${j.title} ${j.company} ${j.location}`.toLowerCase().includes(q));
    if (keys.length > 1 && jobs.length) list.appendChild(el("li", "region-head", `${label(k)} · ${jobs.length}`));
    jobs.forEach((j) => list.appendChild(card(j)));
    total += jobs.length;
  }
  if (loading) {
    if (!data[current] && current !== "all") for (let i = 0; i < 4; i++) list.appendChild(el("li", "skel"));
    setStatus("Loading jobs from LinkedIn…");
  } else if ($("status").classList.contains("error")) {
    /* keep error */
  } else if (!total) {
    setStatus("No jobs match. Try different keywords or filters.");
  } else {
    setStatus(`${total} job${total > 1 ? "s" : ""} in the last 24 hours`);
  }
}

const hue = (s) => [...s].reduce((a, c) => a + c.charCodeAt(0), 0) % 360;
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
function initial(j) {
  const d = el("div", "avatar", (j.company || "?")[0].toUpperCase());
  d.style.background = `hsl(${hue(j.company || "")} 55% 45%)`;
  return d;
}

function card(j) {
  const li = el("li", "job");
  let av;
  if (j.logo) {
    av = el("img", "avatar");
    av.src = j.logo; av.alt = ""; av.loading = "lazy";
    av.onerror = () => av.replaceWith(initial(j));
  } else av = initial(j);

  const info = el("div", "info");
  const h = el("h3");
  const a = el("a", "", j.title);
  a.href = j.url; a.target = "_blank"; a.rel = "noopener";
  h.appendChild(a);
  const chips = el("div", "chips");
  if (j.location) chips.appendChild(el("span", "chip", "📍 " + j.location));
  if (j.ago) chips.appendChild(el("span", "chip new", "🕒 " + j.ago));
  info.append(h, el("div", "company", j.company), chips);

  const actions = el("div", "actions");
  const view = el("a", "btn go", "View on LinkedIn ↗");
  view.href = j.url; view.target = "_blank"; view.rel = "noopener";
  actions.append(view);

  li.append(av, info, actions);
  return li;
}

$("filters").addEventListener("submit", (e) => { e.preventDefault(); data = {}; markTabs(); load(); });
$("local").addEventListener("input", render);
$("limit").addEventListener("change", () => { data = {}; markTabs(); load(); });
markTabs();
load();
