import { test } from "node:test";
import assert from "node:assert/strict";
import { certificateUrl } from "../projects.ts";

const PREFIX = "https://parivesh.nic.in/certificates/";

test("a letter's path is read under the certificate prefix", () => {
  assert.equal(certificateUrl(PREFIX, "A/65/1/x.pdf"), PREFIX + "A/65/1/x.pdf");
});

test("a letter the register gives on another server keeps its own address", () => {
  const elsewhere = "http://164.100.213.216/E-sign/Esign/ECL_AUTH_30F653_IA_TG_IND3_414428_2023.pdf";
  assert.equal(certificateUrl(PREFIX, elsewhere), elsewhere);
});

test("no letter is no link", () => {
  assert.equal(certificateUrl(PREFIX, ""), null);
});
