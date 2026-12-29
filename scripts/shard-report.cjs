// Keep only test ids, locations and outcomes. No screenshots, network data or error bodies.
const fs = require('node:fs');
const path = require('node:path');
module.exports = class ShardReport {
  onBegin(_config, suite) { this.tests = suite.allTests(); }
  onEnd(result) {
    const rows = this.tests.map(t => ({
      id: t.id, file: path.basename(t.location.file), line: t.location.line,
      status: t.results.at(-1)?.status ?? 'missing',
      ms: t.results.reduce((total, r) => total + r.duration, 0),
    }));
    fs.writeFileSync(process.env.SHARD_REPORT, JSON.stringify({status: result.status, rows}));
  }
};
