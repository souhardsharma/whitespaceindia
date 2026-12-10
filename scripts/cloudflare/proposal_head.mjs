// Every /instruments/consent/<id> is one static page (app/instruments/consent/view),
// so its HTML names the shelf's generic title and no canonical, and the
// proposal's own head is set in the browser (lib/instruments/head.ts). Search
// Console grouped 88 such pages as "Duplicate without user-selected canonical"
// on 2026-12-10: a crawler that reads the HTML before the script runs sees one
// page under 92,000 addresses.
//
// The Pages Function in functions/instruments/consent/[id].js writes the
// proposal's title, canonical and robots rule into that HTML from the same
// static row file the page reads. Anything that goes wrong serves the page
// unchanged, as before. The project fails open: past the daily function cap
// Pages serves the static page without running this.

export const ORIGIN = "https://whitespaceindia.pages.dev"; // lib/site.ts PRIMARY_ORIGIN
export const VIEW_PATH = "/instruments/consent/view";
export const ROW_BUCKETS = 4096; // lib/instruments/bundle.ts, proposal_pages.mjs
const SUFFIX = " | People & Consent";
const NOINDEX = "noindex, follow";

// Row columns, as SHARD_FIELDS in build_data.py publishes them.
const NO = 2;
const NAME = 3;
const AGENCY = 4;
const DISTRICT = 11;

/** The page's title, exactly as ProposalView's headFor() writes it. */
export function proposalTitle(name, no) {
  const full = name || `Proposal ${no}`;
  const short = full.length > 90 ? full.slice(0, 87).replace(/\s+\S*$/, "") + "…" : full;
  return short + SUFFIX;
}

export function rowPath(id) {
  return `/view/consent/rows/${Number(id) % ROW_BUCKETS}.json`;
}

/** {title, description, canonical, index} for one row of a row file, or null. */
export function headOf(id, entry) {
  const r = entry?.r;
  if (!Array.isArray(r) || String(r[0]) !== id) return null;
  const placed = r[DISTRICT] != null;
  const lead = [r[AGENCY], r[NO]].filter(Boolean).join(" · ");
  return {
    title: proposalTitle(r[NAME], r[NO]),
    description: lead + (placed
      ? ". Who lives where this project would be built, and which duties of consultation and consent apply there."
      : ". The filing names no district this instrument can place, so the page gives the proposal's record and its appraisal."),
    canonical: `${ORIGIN}/instruments/consent/${id}`,
    index: placed,
  };
}

function escapeHtml(text) {
  return String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function setContent(html, attr, key, value) {
  const tag = new RegExp(`<meta ${attr}="${key}" content="[^"]*"\\s*/?>`, "g");
  return html.replace(tag, `<meta ${attr}="${key}" content="${escapeHtml(value)}"/>`);
}

/** The view page's HTML with one proposal's head written into it. */
export function withHead(html, head) {
  let out = html.replace(/<title>[^<]*<\/title>/, `<title>${escapeHtml(head.title)}</title>`);
  out = setContent(out, "name", "description", head.description);
  out = setContent(out, "property", "og:title", head.title);
  out = setContent(out, "property", "og:description", head.description);
  if (!head.index) {
    out = setContent(out, "name", "robots", NOINDEX);
    out = setContent(out, "name", "googlebot", NOINDEX);
  }
  const links = `<link rel="canonical" href="${escapeHtml(head.canonical)}"/>` +
    `<meta property="og:url" content="${escapeHtml(head.canonical)}"/>`;
  return out.replace("</head>", `${links}</head>`);
}

/** Pages Function handler: the view page, with the proposal's head where it can be found. */
export async function serveProposal(context) {
  const { request, env, params } = context;
  const id = String(params.id ?? "");
  const page = await env.ASSETS.fetch(new URL(VIEW_PATH, request.url));
  if (!/^\d+$/.test(id) || page.status !== 200) return page;
  try {
    const rows = await env.ASSETS.fetch(new URL(rowPath(id), request.url));
    const head = rows.status === 200 ? headOf(id, (await rows.json())[id]) : null;
    if (!head) return page;
    const html = withHead(await page.clone().text(), head);
    const headers = new Headers(page.headers);
    headers.delete("content-length");
    headers.delete("etag");
    headers.set("x-proposal-head", "1");
    return new Response(html, { status: 200, headers });
  } catch {
    // The page unchanged is what every proposal was served before this existed.
    return page;
  }
}
