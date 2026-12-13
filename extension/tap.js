// Page-context functions for gemini-piggyback capture (injected via
// chrome.scripting.executeScript with world: "MAIN"). They must stay
// self-contained: no references to popup/background scope. Session
// values live only in the page's window.__tiercTap until you
// export them to files; the extension itself stores no values
// (popup storage keeps counts and timestamps only).

function installTap() {
  if (window.__tiercTap) return "already";
  var tap = { binds: [], posts: [], polls: [] };
  var XO = XMLHttpRequest.prototype.open;
  var XS = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (m, u) {
    this.__tiercM = m;
    this.__tiercU = String(u);
    return XO.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function (body) {
    var u = this.__tiercU || "";
    if (u.indexOf("processSession") >= 0) {
      var rec = {
        method: this.__tiercM,
        url: u,
        body: body == null ? null : String(body),
      };
      var slot =
        this.__tiercM === "POST"
          ? rec.body && rec.body.indexOf("count=1") >= 0
            ? tap.posts
            : tap.binds
          : tap.polls;
      slot.push(rec);
    }
    return XS.apply(this, arguments);
  };
  window.__tiercTap = tap;
  return "installed";
}

function extractCapture() {
  var tap = window.__tiercTap;
  if (!tap) return { error: "tap not installed (click Arm capture first)" };
  function entries(rec) {
    return Array.from(new URLSearchParams(rec.body || "").entries());
  }
  function findReq(rec, prefix) {
    var e = entries(rec).find(function (x) {
      return x[0].indexOf(prefix) === 0;
    });
    return e ? { key: e[0], val: e[1] } : null;
  }
  function countOf(rec) {
    return new URLSearchParams(rec.body || "").get("count");
  }
  function ofsOf(rec) {
    return new URLSearchParams(rec.body || "").get("ofs");
  }
  var all = tap.binds.concat(tap.posts);
  var mergedRec = all.find(function (r) {
    return countOf(r) === "2";
  });
  var bindRec = null;
  if (mergedRec) {
    var mergedRid = parseInt(new URL(mergedRec.url).searchParams.get("RID") || "0", 10);
    bindRec = tap.binds.find(function (b) {
      return (
        countOf(b) === "0" &&
        parseInt(new URL(b.url).searchParams.get("RID") || "0", 10) === mergedRid - 1
      );
    });
  }
  if (!bindRec) {
    bindRec =
      tap.binds.find(function (b) {
        return countOf(b) === "0";
      }) || tap.binds[0];
  }
  var prePost = tap.posts.find(function (p) {
    return ofsOf(p) === "0" && countOf(p) === "1";
  });
  var m0 = mergedRec ? findReq(mergedRec, "req0_") : null;
  var m1 = mergedRec ? findReq(mergedRec, "req1_") : null;
  var pre = prePost ? findReq(prePost, "req0_") : null;
  var headersRaw = "";
  try {
    headersRaw = new URL(bindRec.url).searchParams.get("$httpHeaders") || "";
  } catch (e) {}
  return {
    bind_url: bindRec ? bindRec.url : null,
    preamble_b64: pre ? pre.val : m0 ? m0.val : null,
    req_key: pre ? pre.key : m0 ? m0.key : null,
    merged_req0_b64: m0 ? m0.val : null,
    merged_req0_key: m0 ? m0.key : null,
    merged_req1_b64: m1 ? m1.val : null,
    merged_req1_key: m1 ? m1.key : null,
    signed_in: headersRaw.toLowerCase().indexOf("authorization:") >= 0,
    captured_at: new Date().toISOString(),
    counts: { binds: tap.binds.length, posts: tap.posts.length, polls: tap.polls.length },
  };
}
