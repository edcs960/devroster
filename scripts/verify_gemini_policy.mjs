// Checks DevRoster's Gemini admin policy and ignore file with an installed Gemini CLI core package
// (T-30 part 2). No model call: the policy file goes through Gemini's own TOML loader and policy
// engine (RE2, compiled size limit), the ignore file through its file discovery service, and the
// path helpers the edit tools use show what an absolute path becomes.
// Run through scripts/verify_gemini_policy.py, which writes the files and the expected decisions.
// Usage: node scripts/verify_gemini_policy.mjs <core package folder> <cases.json>
import fs from 'node:fs';
import path from 'node:path';
import {pathToFileURL} from 'node:url';

const [corePackage, casesFile] = process.argv.slice(2);
const core = await import(pathToFileURL(path.join(corePackage, 'dist', 'index.js')).href);
const input = JSON.parse(fs.readFileSync(casesFile, 'utf8'));
const report = {version: JSON.parse(fs.readFileSync(path.join(corePackage, 'package.json'), 'utf8')).version, failures: []};

const loaded = await core.loadPoliciesFromToml([input.policy], () => 4);
const problems = loaded.errors.filter(error => error.severity !== 'warning');
report.rules = loaded.rules.length;
report.load_errors = problems.map(error => `${error.errorType}: ${error.message} ${error.details ?? ''}`.trim());
const expected = input.rule_count;
if (problems.length) report.failures.push('policy rules were skipped or rejected');
if (loaded.rules.length !== expected) report.failures.push(`loaded ${loaded.rules.length} rules, expected ${expected}`);

for (const [file, rules] of Object.entries(input.extra_policies ?? {})) {
  const extra = await core.loadPoliciesFromToml([file], () => 4);
  const bad = extra.errors.filter(error => error.severity !== 'warning');
  if (bad.length || extra.rules.length !== rules) report.failures.push(`${path.basename(file)}: ${extra.rules.length}/${rules} rules, ${bad.map(e => e.message).join('; ')}`);
}

// The longest POSIX root must refuse a secret folder too, not only load.
if (input.longest_policy) {
  const longest = await core.loadPoliciesFromToml([input.longest_policy], () => 4);
  const longEngine = new core.PolicyEngine({rules: longest.rules, nonInteractive: true});
  for (const [tool, file, expect] of [['write_file', '/secrets/config.json', 'deny'], ['read_file', '/secrets/config.json', 'deny'], ['write_file', '/src/main.py', 'allow']]) {
    const result = await longEngine.check({name: tool, args: {file_path: input.longest_root + file, content: 'x'}}, undefined);
    const decision = String(result.decision).toLowerCase();
    if (decision !== expect) report.failures.push(`longest ${tool} ${file}: ${decision}, expected ${expect}`);
  }
}

// The worst Windows root must still refuse a secret folder (its deny rule was the one at risk).
if (input.windows_policy) {
  const win = await core.loadPoliciesFromToml([input.windows_policy], () => 4);
  const winEngine = new core.PolicyEngine({rules: win.rules, nonInteractive: true});
  for (const [tool, file, expect] of [['write_file', '\\secrets\\config.json', 'deny'], ['read_file', '\\secrets\\config.json', 'deny'], ['write_file', '\\src\\main.py', 'allow']]) {
    const result = await winEngine.check({name: tool, args: {file_path: input.windows_root + file, content: 'x'}}, undefined);
    const decision = String(result.decision).toLowerCase();
    if (decision !== expect) report.failures.push(`windows longest ${tool} ${file}: ${decision}, expected ${expect}`);
  }
}

const engine = new core.PolicyEngine({rules: loaded.rules, nonInteractive: true});
report.decisions = [];
for (const item of input.decisions) {
  const result = await engine.check({name: item.tool, args: item.args}, undefined);
  const decision = String(result.decision).toLowerCase();
  report.decisions.push({tool: item.tool, args: item.args, decision});
  if (decision !== item.expect) report.failures.push(`${item.tool} ${JSON.stringify(item.args)}: ${decision}, expected ${item.expect}`);
}

const discovery = new core.FileDiscoveryService(input.workspace, {
  respectGitIgnore: true, respectGeminiIgnore: true, customIgnoreFilePaths: [input.ignore_relative],
});
report.ignored = {};
for (const [file, shouldIgnore] of Object.entries(input.ignore_cases)) {
  const ignored = discovery.shouldIgnoreFile(path.join(input.workspace, file));
  report.ignored[file] = ignored;
  if (ignored !== shouldIgnore) report.failures.push(`ignore ${file}: ${ignored}, expected ${shouldIgnore}`);
}

// What the edit tools do to an absolute path before writing (edit.js / write-file.js).
report.paths = {};
for (const [raw, expected] of Object.entries(input.path_forms)) {
  let resolved;
  try { resolved = core.resolveToRealPath(core.resolveDefensiveToolPath(raw, input.workspace)); }
  catch (error) { resolved = 'error: ' + error.message; }
  report.paths[raw] = resolved;
  if (resolved !== expected) report.failures.push(`path ${raw}: ${resolved}, expected ${expected}`);
}

// The engine logs its own debug lines to stdout; the report goes to a file next to the cases.
fs.writeFileSync(casesFile.replace(/\.json$/, '') + '.report.json', JSON.stringify(report, null, 2));
process.exit(report.failures.length ? 1 : 0);
