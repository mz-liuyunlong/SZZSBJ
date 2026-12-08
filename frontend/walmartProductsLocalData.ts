import type { Plugin } from 'vite'
import { execFile } from 'node:child_process'

// WALMART_SERVER_READ_V1
const READ_ONLY_SCRIPT = "import json\nimport sys\nfrom pathlib import Path\n\nROOT = Path('/root/szzsbj-walmart-products')\nLIMIT = 200 * 1024 * 1024\n\ndef load(path, schema):\n    with path.open('rb') as f:\n        raw = f.read(LIMIT + 1)\n    if len(raw) > LIMIT:\n        raise ValueError('SNAPSHOT_TOO_LARGE')\n    obj = json.loads(raw)\n    if not isinstance(obj, dict) or obj.get('schema') != schema or not isinstance(obj.get('rows'), list):\n        raise ValueError('INVALID_SNAPSHOT_SCHEMA')\n    return obj\n\ndef merge(base, ext):\n    if not isinstance(base.get('stores'), list):\n        raise ValueError('INVALID_STORE_LIST')\n    ids = {}\n    for row in base['rows']:\n        k = (row['store'], row['item']['Item ID'], row['item']['SKU'])\n        if not all(isinstance(x, str) and x for x in k) or k in ids:\n            raise ValueError('INVALID_BASE_IDENTITY')\n        ids[k] = row\n    seen = set()\n    for x in ext['rows']:\n        k = (x['store'], x['itemId'], x['sku'])\n        if k in seen or k not in ids:\n            raise ValueError('EXTENDED_IDENTITY_MISMATCH')\n        seen.add(k)\n        r = ids[k]\n        extra = x['extra']\n        if not isinstance(extra, dict) or any(not isinstance(v, list) or any(not isinstance(i, dict) for i in v) for v in extra.values()):\n            raise ValueError('INVALID_EXTENDED_RECORDS')\n        r.setdefault('extra', {}).update(extra)\n        q = extra.get('listingQuality', [])\n        if len(q) == 1 and isinstance(q[0].get('scoreDetails'), dict):\n            a = q[0]\n            attrs = (a['scoreDetails'].get('contentAndDiscoverability') or {}).get('issues') or []\n            if isinstance(attrs, list) and attrs:\n                r['qualityObservedAt'] = a.get('observedAt')\n                r['quality'] = {'itemId': k[1], 'sku': k[2], 'qualityScore': (a.get('qualityScoreData') or {}).get('score'), 'attributes': [{'name': v.get('attributeName'), 'value': v.get('attributeValue'), 'score': v.get('score'), 'issues': v.get('issues') or []} for v in attrs if isinstance(v, dict) and v.get('attributeName')]}\n        w = extra.get('WFS_STORAGE_FEE', [])\n        if len(w) == 1:\n            a = w[0]; v = a.get('data', {}); keys = ('Length (in)', 'Width (in)', 'Height (in)', 'Weight (lb)')\n            if all(v.get(key) for key in keys):\n                r['wfs'] = {key: v[key] for key in keys}\n                r['wfsObservedAt'] = a.get('observedAt')\n                r['wfsPeriod'] = a.get('period')\n    base['extendedCoverage'] = ext.get('coverage', [])\n    base['extendedMatching'] = ext.get('matching', [])\n    base['extendedGeneratedAt'] = ext['generatedAt']\n    return base\n\ndef main():\n    base = load(ROOT / 'WALMART_PRODUCTS.json', 'szzsbj.walmart-products.local.v1')\n    ext = load(ROOT / 'extended-v1/WALMART_PRODUCTS_EXTENDED.json', 'szzsbj.walmart-products.extended.v1')\n    raw = json.dumps(merge(base, ext), ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')\n    if len(raw) > LIMIT:\n        raise ValueError('MERGED_SNAPSHOT_TOO_LARGE')\n    sys.stdout.buffer.write(raw)\n\nif __name__ == '__main__':\n    main()\n"
let inFlight: Promise<string> | undefined
function readServerSnapshot(): Promise<string> {
  if (inFlight) return inFlight
  inFlight = new Promise<string>((resolve, reject) => {
    const child = execFile('ssh', [
      '-T', '-C', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
      '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=15',
      '-o', 'ServerAliveCountMax=2', 'root@42.193.254.170', 'python3 -',
    ], { encoding: 'utf8', timeout: 120000, maxBuffer: 200 * 1024 * 1024 },
    (error, stdout, stderr) => {
      if (error) {
        console.error('[Walmart Server Read]', {
          code: error.code,
          signal: error.signal,
          killed: error.killed,
          stderr: String(stderr ?? '').slice(0, 2000),
        })
        reject(new Error('WALMART_SERVER_READ_FAILED'))
        return
      }
      resolve(stdout)
    })
    child.stdin?.on('error', () => { /* execFile callback reports exit */ })
    child.stdin?.end(READ_ONLY_SCRIPT)
  }).finally(() => { inFlight = undefined })
  return inFlight
}
/** DEV-only bridge: fixed read-only server snapshots, no credentials in browser. */
export function walmartProductsLocalData(): Plugin {
  return {
    name: 'szzsbj-walmart-products-local-data',
    apply: 'serve',
    configureServer(server) {
      server.middlewares.use('/__local/walmart-products', async (req, res) => {
        const host = req.headers.host ?? ''
        const origin = req.headers.origin
        const remote = req.socket.remoteAddress ?? ''
        if (!/^(localhost|127\.0\.0\.1|\[::1\])(?::\d+)?$/.test(host) ||
            !['127.0.0.1','::1','::ffff:127.0.0.1'].includes(remote) ||
            (origin && origin !== `http://${host}` && origin !== `https://${host}`) ||
            req.headers['sec-fetch-site'] === 'cross-site') {
          res.statusCode = 403; res.end(); return
        }
        if (req.method !== 'GET' || (req.url && req.url !== '/')) {
          res.statusCode = 405; res.end(); return
        }
        try {
          const payload = await readServerSnapshot()
          if (res.destroyed) return
          res.setHeader('Content-Type', 'application/json; charset=utf-8')
          res.setHeader('Cache-Control', 'no-store')
          res.setHeader('X-Content-Type-Options', 'nosniff')
          res.end(payload)
        } catch {
          if (!res.destroyed) {
            res.statusCode = 502
            res.setHeader('Content-Type', 'application/json; charset=utf-8')
            res.setHeader('Cache-Control', 'no-store')
            res.end(JSON.stringify({ error: 'WALMART_SERVER_READ_FAILED' }))
          }
        }
      })
    },
  }
}
