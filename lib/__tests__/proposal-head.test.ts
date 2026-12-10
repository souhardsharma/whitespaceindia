/**
 * The Pages Function in front of proposal pages
 * (scripts/cloudflare/proposal_head.mjs): the HTML a crawler reads names the
 * proposal, the canonical is the primary origin's, an unplaced proposal is
 * noindex, and anything that goes wrong serves the page as it was.
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import {
  headOf, withHead, proposalTitle, rowPath, serveProposal, ORIGIN, ROW_BUCKETS, VIEW_PATH,
} from "../../scripts/cloudflare/proposal_head.mjs";
import { PRIMARY_ORIGIN } from "../site.ts";

const VIEW = `<html><head><title>Proposal | People &amp; Consent</title>` +
  `<meta name="description" content="One environmental clearance proposal."/>` +
  `<meta name="robots" content="index, follow"/>` +
  `<meta name="googlebot" content="index, follow, max-image-preview:large, max-snippet:-1"/>` +
  `<meta property="og:title" content="Proposal | People &amp; Consent"/>` +
  `<meta property="og:description" content="One environmental clearance proposal."/></head><body>x</body></html>`;

function row(id: string, district: number | null, name = "Sand Mining <Block> \"04\" & Ghat") {
  const r: unknown[] = Array(44).fill(null);
  Object.assign(r, { 0: id, 2: "SIA/BR/MIN/413687/2023", 3: name, 4: "MUNNA KUMAR", 11: district });
  return { s: "bihar", r, e: [] };
}

test("the canonical is built on the primary origin", () => {
  assert.equal(ORIGIN, PRIMARY_ORIGIN);
});

test("the bucket count is the one the page generator writes", () => {
  const generator = fs.readFileSync(path.join("scripts", "instruments", "proposal_pages.mjs"), "utf8");
  assert.match(generator, new RegExp(`\\b${ROW_BUCKETS}\\b`));
  assert.equal(rowPath("2420736"), `/view/consent/rows/${2420736 % ROW_BUCKETS}.json`);
});

test("the title is cut on a word boundary, as the page cuts it", () => {
  const long = "Expansion of the integrated steel plant from 3.0 MTPA to 5.0 MTPA at village Something in a long district name";
  const title = proposalTitle(long, "X");
  assert.ok(title.endsWith("… | People & Consent"));
  const kept = title.slice(0, title.indexOf("…"));
  assert.ok(long.startsWith(kept) && long[kept.length] === " ", kept);
  assert.equal(proposalTitle("", "SIA/1"), "Proposal SIA/1 | People & Consent");
});

test("a placed proposal gets its own title, description and canonical, and stays indexable", () => {
  const head = headOf("2420736", row("2420736", 238));
  assert.ok(head);
  const html = withHead(VIEW, head);
  assert.match(html, /<title>Sand Mining &lt;Block&gt; &quot;04&quot; &amp; Ghat \| People &amp; Consent<\/title>/);
  assert.match(html, /<link rel="canonical" href="https:\/\/whitespaceindia\.pages\.dev\/instruments\/consent\/2420736"\/>/);
  assert.match(html, /<meta property="og:url" content="https:\/\/whitespaceindia\.pages\.dev\/instruments\/consent\/2420736"\/>/);
  assert.match(html, /<meta name="description" content="MUNNA KUMAR · SIA\/BR\/MIN\/413687\/2023\. Who lives/);
  assert.match(html, /<meta name="robots" content="index, follow"\/>/);
  assert.equal(html.match(/<title>/g)?.length, 1);
  assert.equal(html.match(/rel="canonical"/g)?.length, 1);
});

test("an unplaced proposal is noindex for every robot tag", () => {
  const html = withHead(VIEW, headOf("5", row("5", null))!);
  assert.match(html, /<meta name="robots" content="noindex, follow"\/>/);
  assert.match(html, /<meta name="googlebot" content="noindex, follow"\/>/);
});

test("a row for another id, or none, gives no head", () => {
  assert.equal(headOf("7", row("8", 1)), null);
  assert.equal(headOf("7", undefined), null);
});

function assets(files: Record<string, string>, fail = false) {
  return {
    async fetch(url: URL) {
      if (fail && url.pathname !== VIEW_PATH) throw new Error("network");
      const body = files[url.pathname];
      return body === undefined ? new Response("no", { status: 404 }) : new Response(body, {
        status: 200, headers: { "content-type": "text/html; charset=utf-8", etag: "\"abc\"" },
      });
    },
  };
}

function call(id: string, env: { ASSETS: ReturnType<typeof assets> }) {
  const request = new Request(`https://whitespaceindia.pages.dev/instruments/consent/${id}`);
  return serveProposal({ request, env, params: { id } });
}

test("the function writes the head into the view page it serves", async () => {
  const env = { ASSETS: assets({ [VIEW_PATH]: VIEW, [rowPath("2420736")]: JSON.stringify({ "2420736": row("2420736", 238) }) }) };
  const res = await call("2420736", env);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("x-proposal-head"), "1");
  assert.equal(res.headers.get("etag"), null);
  assert.match(await res.text(), /instruments\/consent\/2420736"/);
});

test("an id the register does not hold gets the page unchanged", async () => {
  const env = { ASSETS: assets({ [VIEW_PATH]: VIEW, [rowPath("99")]: JSON.stringify({}) }) };
  const res = await call("99", env);
  assert.equal(await res.text(), VIEW);
});

test("an address that is not all digits gets the page unchanged", async () => {
  const env = { ASSETS: assets({ [VIEW_PATH]: VIEW }) };
  assert.equal(await (await call("12x", env)).text(), VIEW);
});

test("a failed row read serves the page unchanged", async () => {
  const env = { ASSETS: assets({ [VIEW_PATH]: VIEW }, true) };
  const res = await call("2420736", env);
  assert.equal(res.status, 200);
  assert.equal(await res.text(), VIEW);
});
