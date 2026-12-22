#!/usr/bin/env node
// Patches the nightscout-connect glooko driver to fetch CGM data via the v3
// API instead of the broken v2 endpoint (which returns 422 for CamAPS FX).
// Run inside the glooko-bridge container or against the named volume.

const fs = require('fs');
const path = require('path');

const BASE = process.argv[2] || '/app';
const INDEX = path.join(BASE, 'lib/sources/glooko/index.js');
const CGM_HELPER = path.join(BASE, 'lib/sources/glooko/convert_cgm.js');

// --- 1. Create the CGM converter module ---
fs.writeFileSync(CGM_HELPER, `
// Convert Glooko v3 API CGM series into Nightscout SGV entries
function generate_nightscout_entries(v3series) {
  var entries = [];
  var allSeries = [].concat(
    v3series.cgmHigh || [],
    v3series.cgmLow || [],
    v3series.cgmNormal || []
  );

  allSeries.forEach(function(point) {
    if (!point.timestamp || point.y === undefined) return;
    var date = new Date(point.timestamp);
    entries.push({
      type: "sgv",
      sgv: Math.round(point.y * 18.0182),  // mmol/L -> mg/dL
      dateString: date.toISOString(),
      date: date.getTime(),
      direction: "NONE",
      device: "glooko-bridge"
    });
  });

  entries.sort(function(a, b) { return b.date - a.date; });
  console.log("GLOOKO CGM entries converted:", entries.length);
  return entries;
}
module.exports.generate_nightscout_entries = generate_nightscout_entries;
`.trimStart());
console.log('Created', CGM_HELPER);

// --- 2. Patch glooko/index.js ---
let src = fs.readFileSync(INDEX, 'utf8');
const backup = INDEX + '.bak';
if (!fs.existsSync(backup)) {
  fs.writeFileSync(backup, src);
  console.log('Backed up to', backup);
}

// 2a. Add require for convert_cgm
if (!src.includes("require('./convert_cgm')")) {
  src = src.replace(
    "var helper = require('./convert');",
    "var helper = require('./convert');\nvar cgmHelper = require('./convert_cgm');"
  );
}

// 2b. Add v3 CGM fetch inside dataFromSession.
//     The v2 /api/v2/cgm/readings returns 422 for CamAPS FX data.
//     The v3 /api/v3/graph/data endpoint works (same as the Glooko web UI).
//     Replace the Promise.all block to include a v3 fetch.
if (!src.includes('v3CgmUrl')) {
  // Replace the line that fetches LatestCGMReadings with a v3 API call
  src = src.replace(
    'fetcher(constructUrl(Defaults.LatestCGMReadings)),',
    [
      '// v2 CGM endpoint returns 422 for CamAPS FX; use v3 API instead',
      "        (function() {",
      "          var v3CgmUrl = '/api/v3/graph/data?patient=' + session.user.userLogin.glookoCode",
      "            + '&startDate=' + startDate.toISOString()",
      "            + '&endDate=' + myDate.toISOString()",
      "            + '&series[]=cgmHigh&series[]=cgmLow&series[]=cgmNormal';",
      "          var authHeaders = {};",
      "          Object.keys(default_headers).forEach(function(k) { authHeaders[k] = default_headers[k]; });",
      "          authHeaders['Cookie'] = session.cookies;",
      "          return http.get(v3CgmUrl, { headers: authHeaders })",
      "            .then(function(r) { console.log('v3 CGM fetch OK, keys:', Object.keys(r.data.series || {})); return r.data; })",
      "            .catch(function(e) { console.log('v3 CGM fetch error:', e.message); return { series: {} }; });",
      "        })(),"
    ].join('\n')
  );
}

// 2c. Update the results handler to pull v3 series data.
//     results[2] is now the v3 response ({ series: { cgmHigh: [...], ... } })
if (!src.includes('v3cgm')) {
  src = src.replace(
    'readings: results[2].readings',
    'readings: (results[2].readings || []),\n            v3cgm: (results[2].series || {})'
  );
}

// 2d. Replace the empty entries array with converted CGM entries
if (src.includes("return { entries: [ ], treatments };")) {
  src = src.replace(
    "return { entries: [ ], treatments };",
    "var entries = cgmHelper.generate_nightscout_entries(batch.v3cgm || {});\n      return { entries: entries, treatments };"
  );
}

fs.writeFileSync(INDEX, src);
console.log('Patched', INDEX);

// --- 3. Verify ---
const patched = fs.readFileSync(INDEX, 'utf8');
const checks = {
  'cgmHelper require': patched.includes("require('./convert_cgm')"),
  'v3CgmUrl': patched.includes('v3CgmUrl'),
  'v3cgm in results': patched.includes('v3cgm'),
  'generate_nightscout_entries': patched.includes('generate_nightscout_entries'),
};
Object.entries(checks).forEach(([k, v]) => console.log(v ? '  OK' : '  MISSING', k));
const allOk = Object.values(checks).every(Boolean);
console.log(allOk ? '\nAll patches applied.' : '\nSome patches FAILED — check manually.');
process.exit(allOk ? 0 : 1);
