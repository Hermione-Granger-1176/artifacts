import test from 'node:test';
import assert from 'node:assert/strict';
import { copyFileSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { runOverrideCheck } from '../../../scripts/check-overrides.mjs';

const BRACES = 'braces high GHSA-GRV7-FG5C-XMJG';
const OTHER = 'deepmerge low GHSA-7JJP-H5Q6-43QM';
const NESTED = 'node_modules/other/node_modules/braces';

/**
 * Run the check in a temporary repository with npm and the audit replaced.
 * `tree` receives the overrides of a trial and returns the affected copies of
 * each advisory, as `{ advisory: { path: "version source" } }`, or throws what
 * npm install would.
 */
function runCheck(t, { overrides, tree, fix = false }) {
  const rootDir = mkdtempSync(join(tmpdir(), 'override-test-'));
  t.after(() => rmSync(rootDir, { recursive: true, force: true }));
  const pkgPath = join(rootDir, 'package.json');
  writeFileSync(pkgPath, JSON.stringify({ name: 'x', ...(overrides && { overrides }) }));
  writeFileSync(join(rootDir, 'package-lock.json'), '{"packages":{"from":"the repository"}}');
  copyFileSync('.npmrc', join(rootDir, '.npmrc'));

  const calls = [];
  const lines = [];
  const execSyncImpl = (command, { cwd, env }) => {
    const manifest = JSON.parse(readFileSync(join(cwd, 'package.json'), 'utf8'));
    const lockPath = join(cwd, 'package-lock.json');
    const lock = readFileSync(lockPath, 'utf8');
    calls.push({ command, cwd, env, lock, config: readFileSync(join(cwd, '.npmrc'), 'utf8') });
    const advisories = Object.entries(tree(manifest.overrides ?? {}));
    if (command.startsWith('npm install')) {
      const packages = advisories.flatMap(([, copies]) =>
        Object.entries(copies).map(([path, copy]) => {
          const [version, resolved] = copy.split(' ');
          return [path, { version, resolved }];
        })
      );
      writeFileSync(lockPath, JSON.stringify({ packages: Object.fromEntries(packages) }));
      return '';
    }
    return JSON.stringify(
      Object.fromEntries(advisories.map(([advisory, copies]) => [advisory, Object.keys(copies)]))
    );
  };
  const log = (line) => lines.push(line);
  const status = runOverrideCheck({
    argv: fix ? ['node', 'check-overrides.mjs', '--fix'] : [],
    rootDir,
    python: '.venv/bin/python',
    execSyncImpl,
    consoleObj: { log, error: log }
  });
  const kept = JSON.parse(readFileSync(pkgPath, 'utf8')).overrides;
  return { status, calls, output: lines.join('\n'), kept, rootDir };
}

/** Return the affected copies that depend only on whether the braces override is there. */
const braces = (withOverride, without) => (overrides) => (overrides.braces ? withOverride : without);

test('passes when there are no overrides', (t) => {
  const { status, calls } = runCheck(t, { tree: () => ({}) });
  assert.equal(status, 0);
  assert.equal(calls.length, 0);
});

test('fails on a stale override and changes nothing without --fix', (t) => {
  const { status, output, kept, calls, rootDir } = runCheck(t, {
    overrides: { braces: { '.': '3.0.3' } },
    tree: () => ({})
  });
  assert.equal(status, 1);
  assert.match(output, /braces: no longer needed/);
  assert.match(output, /0 override\(s\) still needed: none/);
  assert.deepEqual(kept, { braces: { '.': '3.0.3' } });
  assert.ok(calls.every(({ cwd }) => cwd !== rootDir));
});

test('each trial starts from the lockfile and npm config, and uses the repository audit', (t) => {
  const { calls, rootDir } = runCheck(t, { overrides: { braces: '3.0.3' }, tree: () => ({}) });
  const installs = calls.filter(({ command }) => command.startsWith('npm install'));
  const audits = calls.filter(({ command }) => command.includes('run_npm_audit'));
  assert.equal(installs.length, 2, 'the baseline and one trial');
  assert.equal(audits.length, 2);
  for (const { lock, config } of installs) {
    assert.match(lock, /from/);
    assert.equal(config, readFileSync('.npmrc', 'utf8'));
  }
  for (const { command, env } of audits) {
    const python = join(rootDir, '.venv/bin/python');
    assert.equal(command, `"${python}" -m scripts.ci.run_npm_audit --findings-json`);
    assert.equal(env.PYTHONPATH, rootDir);
  }
});

const COPY = { [NESTED]: '3.0.2 registry' };
for (const [label, without] of [
  ['adds the advisory', { [BRACES]: COPY, baseline: {} }],
  ['adds a copy', { [BRACES]: { ...COPY, 'node_modules/braces': '3.0.2 registry' } }],
  ['moves a copy', { [BRACES]: { 'node_modules/braces': '3.0.2 registry' } }],
  ['downgrades a copy', { [BRACES]: { [NESTED]: '3.0.1 registry' } }],
  ['replaces a patched fork', { [BRACES]: { [NESTED]: '3.0.2 elsewhere' } }]
]) {
  test(`keeps an override when removing it ${label}`, (t) => {
    const { baseline = { [BRACES]: COPY }, ...trial } = without;
    const { status, output, kept } = runCheck(t, {
      overrides: { braces: '3.0.3' },
      tree: braces(baseline, trial),
      fix: true
    });
    assert.equal(status, 0);
    assert.match(output, /braces: still needed \(audit failure\)/);
    assert.deepEqual(kept, { braces: '3.0.3' });
  });
}

test('an unrelated advisory does not hide a stale override', (t) => {
  const { status, output } = runCheck(t, {
    overrides: { braces: '3.0.3' },
    tree: () => ({ [OTHER]: { 'node_modules/deepmerge': '4.3.1 registry' } })
  });
  assert.equal(status, 1);
  assert.match(output, new RegExp(`with every override in place[^]*${OTHER}`));
});

test('--fix removes only the stale override and updates the lockfile', (t) => {
  const { status, kept, calls, rootDir } = runCheck(t, {
    overrides: { glob: '15.0.14', braces: '3.0.3' },
    tree: braces({}, { [BRACES]: COPY }),
    fix: true
  });
  assert.equal(status, 0);
  assert.deepEqual(kept, { braces: '3.0.3' });
  assert.equal(calls.filter(({ cwd }) => cwd === rootDir).length, 1);
});

test('keeps one of two overrides that are each stale only while the other is there', (t) => {
  const { kept } = runCheck(t, {
    overrides: { glob: '15.0.14', braces: '3.0.3' },
    tree: (overrides) => (Object.keys(overrides).length > 0 ? {} : { [BRACES]: COPY }),
    fix: true
  });
  assert.deepEqual(kept, { braces: '3.0.3' });
});

test('a dependency conflict without the override keeps it', (t) => {
  const { status, output } = runCheck(t, {
    overrides: { braces: '3.0.3' },
    tree: (overrides) => {
      if (!overrides.braces) {
        throw Object.assign(new Error('failed'), { stderr: 'npm error code ERESOLVE' });
      }
      return {};
    }
  });
  assert.equal(status, 0);
  assert.match(output, /still needed \(peer dependency conflict\)/);
});

for (const [label, reason, fails] of [
  ['the current tree conflicts', 'npm error code ERESOLVE', () => true],
  ['npm cannot reach the registry', 'npm error code ENOTFOUND', () => true],
  ['only a trial fails', 'npm error code ENOTFOUND', ({ braces }) => !braces],
  ['the command times out', 'spawnSync /bin/sh ETIMEDOUT', () => true]
]) {
  test(`reports that it could not judge the overrides when ${label}`, (t) => {
    const { status, output, kept } = runCheck(t, {
      overrides: { braces: '3.0.3' },
      tree: (overrides) => {
        if (fails(overrides)) {
          // Node puts stderr in the message, except when the command times out.
          const stderr = reason.startsWith('npm') ? reason : 'npm warn';
          throw Object.assign(new Error(reason), { stderr });
        }
        return {};
      },
      fix: true
    });
    assert.equal(status, 1);
    assert.match(output, /Unable to evaluate overrides/);
    assert.ok(output.includes(reason));
    assert.deepEqual(kept, { braces: '3.0.3' });
  });
}
