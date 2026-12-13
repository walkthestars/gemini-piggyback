/**
 * Reference in-page Tier C client (proven 2026-12-12, signed-out Auto).
 *
 * Runs in the gemini.google.com page's MAIN world. Phase 1 taps one normal
 * UI send to capture {bind template URL, poll URL template, preamble frame,
 * terminator frame, req key}. Phase 2 drives a fresh manual bind/poll with
 * hand-encoded frames and extracts the answer from poll frames.
 *
 * Critical invariant: the terminator frame is sent only AFTER the answer
 * has streamed in. Sending it immediately cancels generation (observed:
 * snapshot+echo only, no answer). Header values (gsessionid) stay in page
 * memory and are never printed by this script.
 *
 * Usage: set window.__TIERC__ = {marker: "STANDALONE9"} before Phase 2,
 * or just run askOnce() after capturePageSend().
 */
(() => {
  "use strict";

  const encB64 = (bytes) => {
    let bin = "";
    for (let i = 0; i < bytes.length; i += 8192) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192));
    }
    return btoa(bin);
  };
  const rand = (n, cs) =>
    Array.from({ length: n }, () => cs[Math.floor(Math.random() * cs.length)]).join("");
  const zx12 = () => rand(12, "abcdefghijklmnopqrstuvwxyz0123456789");

  function encodePromptFrame(prompt) {
    const varint = (v) => {
      const b = [];
      while (v > 127) { b.push((v & 127) | 128); v >>= 7; }
      b.push(v);
      return b;
    };
    const lenField = (no, payload) => [((no << 3) | 2), ...varint(payload.length), ...payload];
    const inner9 = lenField(1, Array.from(new TextEncoder().encode(prompt)));
    const inner = [0x08, 0x01, ...lenField(9, inner9)];
    return encB64(new Uint8Array(lenField(2, inner)));
  }

  function capturePageSend() {
    window.__tiercCap = { bindUrl: null, pollUrl: null, posts: [] };
    const oOpen = XMLHttpRequest.prototype.open;
    const oSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (m, u, ...r) {
      this.__tc = { m, u: String(u || "") };
      return oOpen.call(this, m, u, ...r);
    };
    XMLHttpRequest.prototype.send = function (body) {
      try {
        const c = this.__tc || {};
        const cap = window.__tiercCap;
        if (c.u.includes("processSession")) {
          if (c.m === "POST" && String(body || "").startsWith("count=0")) cap.bindUrl = c.u;
          if (c.m === "GET" && !cap.pollUrl) cap.pollUrl = c.u;
          if (c.m === "POST" && String(body || "").includes("req0_")) cap.posts.push(String(body));
        }
      } catch (e) {}
      return oSend.call(this, body);
    };
    // Caller now sends one normal UI prompt; then call askOnce().
  }

  async function askOnce(promptText) {
    const cap = window.__tiercCap;
    if (!cap || !cap.bindUrl || !cap.pollUrl || cap.posts.length < 3) {
      throw new Error("capturePageSend() + one UI send required first");
    }
    const bindTpl = new URL(cap.bindUrl);
    const pollTpl = new URL(cap.pollUrl);
    const parse = (idx) => {
      const p = new URLSearchParams(cap.posts[idx]);
      for (const [k, v] of p.entries()) if (k.startsWith("req0_")) return { k, v };
      return null;
    };
    const preambleVal = parse(0).v;
    const termVal = parse(2).v;
    const reqKey = parse(0).k;

    const bindRid = 10000 + Math.floor(Math.random() * 90000);
    bindTpl.searchParams.set("RID", String(bindRid));
    bindTpl.searchParams.set("zx", zx12());
    const bindResp = await new Promise((res, rej) => {
      const x = new XMLHttpRequest();
      x.open("POST", bindTpl.toString(), true);
      x.withCredentials = true;
      x.setRequestHeader("Content-Type", "application/x-www-form-urlencoded");
      x.onload = () => res(x);
      x.onerror = rej;
      x.send("count=0");
    });
    const gs = bindResp.getResponseHeader("x-http-session-id");
    const toks = [...bindResp.responseText.matchAll(/"([^"]+)"/g)].map((m) => m[1]);
    const sid = toks.find((t) => t.length >= 20 && t.length <= 30);
    if (!gs || !sid) throw new Error("bind did not yield SID + gsessionid");

    let pollText = "";
    const pu = new URL(pollTpl.origin + pollTpl.pathname);
    pu.searchParams.set("VER", "8");
    pu.searchParams.set("RID", "rpc");
    pu.searchParams.set("gsessionid", gs);
    pu.searchParams.set("SID", sid);
    pu.searchParams.set("AID", "0");
    pu.searchParams.set("CI", "0");
    pu.searchParams.set("TYPE", "xmlhttp");
    pu.searchParams.set("zx", zx12());
    pu.searchParams.set("t", "1");
    const px = new XMLHttpRequest();
    px.open("GET", pu.toString(), true);
    px.withCredentials = true;
    px.addEventListener("progress", () => { pollText = px.responseText || pollText; });
    px.addEventListener("load", () => { pollText = px.responseText || pollText; });
    px.send();
    await new Promise((r) => setTimeout(r, 800));

    const postFrame = (ofs, aid, val, ridOff) =>
      new Promise((res, rej) => {
        const u = new URL(pollTpl.origin + pollTpl.pathname);
        u.searchParams.set("VER", "8");
        u.searchParams.set("gsessionid", gs);
        u.searchParams.set("RID", String(bindRid + ridOff));
        u.searchParams.set("SID", sid);
        u.searchParams.set("AID", aid);
        u.searchParams.set("zx", zx12());
        u.searchParams.set("t", "1");
        const body = new URLSearchParams();
        body.set("count", "1");
        body.set("ofs", String(ofs));
        body.set(reqKey, val);
        const x = new XMLHttpRequest();
        x.open("POST", u.toString(), true);
        x.withCredentials = true;
        x.setRequestHeader("Content-Type", "application/x-www-form-urlencoded");
        x.onload = () => res(x.status);
        x.onerror = rej;
        x.send(body.toString());
      });

    await postFrame(0, "0", preambleVal, 1);
    await postFrame(1, "2", encodePromptFrame(promptText), 2);
    // Invariant: terminator only after the answer has streamed in.
    const deadline = Date.now() + 30000;
    let answer = null;
    while (Date.now() < deadline) {
      answer = extractAnswer(pollText);
      if (answer) break;
      await new Promise((r) => setTimeout(r, 700));
    }
    await postFrame(2, "8", termVal, 3);
    px.abort();
    return answer;
  }

  function extractAnswer(pollText) {
    // Mirrors frames.extract_answer_text: preferred leaf paths first.
    const preferred = new Set(["root.2.7.1.4.4.5.2.1", "root.2.7.1.4.4.27.1.1"]);
    const frames = [];
    let rest = pollText;
    while (rest.length > 0) {
      const nl = rest.indexOf("\n");
      if (nl < 0) break;
      const len = parseInt(rest.slice(0, nl), 10);
      if (!Number.isFinite(len)) break;
      const payload = rest.slice(nl + 1, nl + 1 + len);
      if (payload.length < len) break;
      frames.push(payload);
      rest = rest.slice(nl + 1 + len);
      if (rest.startsWith("\n")) rest = rest.slice(1);
    }
    const dec = (v) => {
      const bin = atob(v.replace(/-/g, "+").replace(/_/g, "/"));
      const a = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) a[i] = bin.charCodeAt(i);
      return a;
    };
    const walk = (bytes, path, depth, out) => {
      if (depth > 8 || out.found) return;
      let i = 0;
      const varint = (i) => {
        let sh = 0, v = 0;
        while (i < bytes.length && sh < 70) {
          const b = bytes[i++];
          v |= (b & 127) * Math.pow(2, sh);
          if (!(b & 128)) break;
          sh += 7;
        }
        return [v, i];
      };
      while (i < bytes.length) {
        let tag; [tag, i] = varint(i);
        const f = tag >> 3, w = tag & 7;
        if (!f) break;
        if (w === 0) { let v; [v, i] = varint(i); }
        else if (w === 2) {
          let ln; [ln, i] = varint(i);
          if (ln > bytes.length - i) break;
          const chunk = bytes.slice(i, i + ln); i += ln;
          const p = path + "." + f;
          let s = null;
          try { s = new TextDecoder("utf-8", { fatal: true }).decode(chunk); } catch (e) {}
          if (s !== null && preferred.has(p) && s.trim()) { out.found = s.trim(); return; }
          walk(chunk, p, depth + 1, out);
          if (out.found) return;
        } else if (w === 5) i += 4;
        else if (w === 1) i += 8;
        else break;
      }
    };
    for (const fp of frames) {
      let arr; try { arr = JSON.parse(fp); } catch (e) { continue; }
      if (!Array.isArray(arr)) continue;
      for (const item of arr) {
        if (!Array.isArray(item) || item.length < 2) continue;
        const pls = Array.isArray(item[1]) ? item[1] : [item[1]];
        for (const pl of pls) {
          if (typeof pl !== "string") continue;
          const out = { found: null };
          try { walk(dec(pl), "root", 0, out); } catch (e) {}
          if (out.found) return out.found;
        }
      }
    }
    return null;
  }

  window.__tierc = { capturePageSend, askOnce, extractAnswer, encodePromptFrame };
})();
