const list = document.getElementById("articles");
const status = document.getElementById("status");
const button = document.getElementById("refresh");
const hintInput = document.getElementById("hint");
const stats = document.getElementById("stats");
const matchedEl = document.getElementById("matched");

const SENTIMENTS = ["positive", "neutral", "negative"];
let counts;
let matched;

function resetStats() {
  counts = { positive: 0, neutral: 0, negative: 0 };
  matched = 0;
  stats.hidden = true;
}

// Without a filter every article counts as matched.
function recordStats(r, filtered) {
  if (!r.error) {
    counts[r.sentiment]++;
    if (!filtered || r.matches) matched++;
  }
  matchedEl.textContent = matched;
  for (const s of SENTIMENTS) document.getElementById("count-" + s).textContent = counts[s];
  stats.hidden = false;
}

function el(tag, className, text) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text !== undefined) e.textContent = text;
  return e;
}

function isHttp(url) {
  try {
    return ["http:", "https:"].includes(new URL(url).protocol);
  } catch {
    return false;
  }
}

function fmtMs(ms) {
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

function thumbnail(r) {
  if (!r.image || !isHttp(r.image)) return null;
  const box = el("div", "thumb");
  const img = el("img");
  img.src = r.image;
  img.alt = "";
  img.loading = "lazy";
  img.referrerPolicy = "no-referrer";
  img.addEventListener("error", () => box.remove());
  box.append(img);
  return box;
}

function render(r, filtered) {
  const card = el("article", "card " + (r.sentiment || ""));
  card.dataset.sentiment = r.sentiment || "";
  if (filtered ? r.matches : !r.error) card.classList.add("matched");
  const thumb = thumbnail(r);
  if (thumb) card.append(thumb);
  const body = el("div", "body");
  const title = el("h2");
  if (r.matches !== null && r.matches !== undefined) {
    title.append(el("span", "match " + (r.matches ? "yes" : "no"), r.matches ? "\u2713" : "\u2717"));
  }
  if (isHttp(r.link)) {
    const a = el("a", "", r.title);
    a.href = r.link;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    title.append(a);
  } else {
    title.append(r.title);
  }
  body.append(title);
  body.append(el("div", "meta", [r.source, r.published].filter(Boolean).join(" · ")));
  if (r.error) {
    body.append(el("div", "error", r.error));
  } else {
    const note = r.text_source === "snippet" ? " [based on headline only]" : "";
    body.append(el("p", "summary", r.summary));
    const badge = el("button", "badge", `${r.sentiment} (${r.score.toFixed(2)})`);
    badge.type = "button";
    badge.title = "Show rationale";
    badge.setAttribute("aria-expanded", "false");
    const rationale = el("p", "rationale", r.rationale + note);
    rationale.hidden = true;
    badge.addEventListener("click", () => {
      rationale.hidden = !rationale.hidden;
      badge.setAttribute("aria-expanded", String(!rationale.hidden));
    });
    body.append(badge, rationale);
  }
  body.append(
    el("div", "diag", `fetch ${fmtMs(r.fetch_ms)}${r.cached ? " (cached)" : ""} \u00b7 LLM ${fmtMs(r.llm_ms)}`)
  );
  card.append(body);
  list.append(card);
  applyFilters();
}

const PAGE_SIZE = 10;
const loader = document.getElementById("loader");
let session = null;
let sentinelVisible = false;

async function loadPage() {
  const s = session;
  if (!s || s.loading || s.done) return;
  s.loading = true;
  loader.hidden = false;
  let received = 0;
  try {
    const params = new URLSearchParams({ limit: PAGE_SIZE, offset: s.offset });
    if (s.hint) params.set("hint", s.hint);
    if (!s.useCache) params.set("use_cache", "false");
    const resp = await fetch(`/api/articles?${params}`, { signal: s.abort.signal });
    const reader = resp.body.pipeThrough(new TextDecoderStream()).getReader();
    let buf = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += value;
      const lines = buf.split("\n");
      buf = lines.pop();
      for (const line of lines) {
        if (!line) continue;
        const r = JSON.parse(line);
        if (r.fatal) throw new Error(r.fatal);
        received++;
        // The feed can shift between pages, so skip articles already shown.
        if (s.seen.has(r.link)) continue;
        s.seen.add(r.link);
        render(r, s.filtered);
        recordStats(r, s.filtered);
        status.textContent = `${s.seen.size} articles`;
      }
    }
    s.offset += PAGE_SIZE;
    if (received < PAGE_SIZE) s.done = true;
  } catch (e) {
    if (e.name === "AbortError") return;
    s.done = true;
    status.textContent = "Failed: " + e.message;
  } finally {
    if (session === s) {
      s.loading = false;
      loader.hidden = true;
      // The loader may still be on screen after a short page, which fires no new observer event.
      if (sentinelVisible && !s.done) loadPage();
    }
  }
}

function start() {
  if (session) session.abort.abort();
  list.replaceChildren();
  resetStats();
  const hint = hintInput.value.trim();
  session = {
    offset: 0,
    hint,
    filtered: Boolean(hint),
    useCache: document.getElementById("use-cache").checked,
    seen: new Set(),
    abort: new AbortController(),
    loading: false,
    done: false,
  };
  status.textContent = "";
  loadPage();
}

// Observe an empty element rather than the loader, which is hidden between pages.
const sentinel = document.createElement("div");
loader.before(sentinel);
new IntersectionObserver(
  (entries) => {
    sentinelVisible = entries[0].isIntersecting;
    if (sentinelVisible) loadPage();
  },
  { rootMargin: "300px" }
).observe(sentinel);

button.addEventListener("click", start);
const activeFilters = new Set();

// Matched is ANDed with the selected sentiments, which are ORed together.
function applyFilters() {
  const sentiments = [...activeFilters].filter((f) => f !== "matched");
  for (const card of list.children) {
    const show =
      (!activeFilters.has("matched") || card.classList.contains("matched")) &&
      (!sentiments.length || sentiments.includes(card.dataset.sentiment));
    card.classList.toggle("filtered-out", !show);
  }
}

for (const btn of stats.querySelectorAll("[data-filter]")) {
  btn.addEventListener("click", () => {
    const f = btn.dataset.filter;
    if (activeFilters.has(f)) activeFilters.delete(f);
    else activeFilters.add(f);
    btn.setAttribute("aria-pressed", String(activeFilters.has(f)));
    applyFilters();
  });
}
hintInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter") start();
});
status.textContent = "Enter an optional filter, then click Load.";
