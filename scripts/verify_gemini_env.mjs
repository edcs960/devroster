// Checks how an installed Gemini CLI loads `.env` files (T-58). No model call, no network: the
// CLI's own `loadEnvironment` runs in a child process whose HOME and GEMINI_CLI_HOME are temporary
// folders, and the bundled dotenv `parse` runs on fixed inputs with harmless display names only.
// Run through scripts/verify_gemini_env.py, which prints the report and can refresh
// tests/fixtures/dotenv_golden.json.
// Usage: node scripts/verify_gemini_env.mjs <gemini-cli bundle folder> <cases.json>
//        node scripts/verify_gemini_env.mjs <bundle> --scenario <scenario.json>   (internal)
import {spawnSync} from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath, pathToFileURL} from 'node:url';

const [bundle, second, third] = process.argv.slice(2);

function chunkWith(text) {
  for (const name of fs.readdirSync(bundle)) {
    if (!name.endsWith('.js')) continue;
    const source = fs.readFileSync(path.join(bundle, name), 'utf8');
    if (source.includes(text)) return {file: path.join(bundle, name), source};
  }
  throw new Error(`no bundle chunk contains ${text}`);
}

if (second === '--scenario') {
  const scenario = JSON.parse(fs.readFileSync(third, 'utf8'));
  const {file} = chunkWith('function loadEnvironment(');
  const loader = await import(pathToFileURL(file).href);
  for (const name of Object.keys(process.env)) if (!scenario.keep.includes(name)) delete process.env[name];
  Object.assign(process.env, scenario.env);
  process.argv = [process.argv[0], 'gemini', ...scenario.argv];
  const before = new Set(Object.keys(process.env));
  loader.loadEnvironment(scenario.settings, scenario.workspace, () => ({isTrusted: true}));
  const loaded = {};
  for (const name of Object.keys(process.env)) {
    if (!before.has(name) || scenario.watch.includes(name)) loaded[name] = process.env[name];
  }
  process.stdout.write(JSON.stringify(loaded));
  process.exit(0);
}

const cases = JSON.parse(fs.readFileSync(second, 'utf8'));
const report = {cli_version: JSON.parse(fs.readFileSync(path.join(bundle, '..', 'package.json'), 'utf8')).version};

// The bundled dotenv: its LINE pattern and parse function, taken verbatim from the bundle.
const {source} = chunkWith('name: "dotenv"');
const versionMatch = source.match(/name: "dotenv",\s*version: "([^"]+)"/);
report.dotenv_version = versionMatch ? versionMatch[1] : null;
const line = source.match(/var LINE = (\/.*\/mg);/)[1];
const start = source.indexOf('function parse', source.indexOf('var LINE = '));
const body = source.slice(start, source.indexOf('\n    }\n', start) + 6);
const parse = new Function(`const LINE = ${line};\n${body.replace(/^function parse\d*/, 'return function parse')}`)();
report.golden = cases.dotenv.map(input => ({input, output: parse(Buffer.from(input, 'utf8'))}));

// Loader scenarios, each in its own process.
const self = fileURLToPath(import.meta.url);
report.scenarios = {};
for (const [name, scenario] of Object.entries(cases.scenarios)) {
  const file = path.join(cases.scratch, `${name}.json`);
  fs.writeFileSync(file, JSON.stringify({keep: ['PATH', 'SYSTEMROOT'], watch: [], argv: [], settings: {}, ...scenario}));
  const run = spawnSync(process.execPath, [self, bundle, '--scenario', file], {encoding: 'utf8', timeout: 60000});
  report.scenarios[name] = run.status === 0 ? JSON.parse(run.stdout) : {error: (run.stderr || '').slice(-400)};
}
process.stdout.write(JSON.stringify(report, null, 2));
