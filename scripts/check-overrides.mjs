#!/usr/bin/env node

/**
 * Checks whether configured npm overrides are still necessary.
 *
 * The check copies package.json, package-lock.json, and .npmrc into a temporary
 * directory, runs `npm install --package-lock-only`, then lists the npm audit
 * findings through scripts/ci/run_npm_audit.py. It does this once with every
 * override in place and again with overrides removed. An override is stale when
 * removing it adds no advisory and no affected copy. A copy is an install path
 * with its version and source, so the override stays when a copy moves, changes
 * version, or stops coming from a patched fork. Reviewed exceptions play no part,
 * because both runs list every finding.
 *
 * Flags:
 *   --fix   Remove stale overrides from package.json and update the lockfile.
 *
 * Exit codes:
 *   0: overrides are still needed, none exist, or --fix succeeded
 *   1: overrides are stale and --fix was not requested, or evaluation failed
 */

import { execSync } from "node:child_process";
import { copyFileSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const DEFAULT_ROOT_DIR = resolve(dirname(fileURLToPath(import.meta.url)), "..");

const INSTALL_COMMAND = "npm install --package-lock-only --ignore-scripts";

/**
 * Delete the named overrides from a package object in place, dropping the
 * `overrides` key itself once none remain.
 * @param {{ overrides: Record<string, unknown> }} pkg - Package object to mutate.
 * @param {string[]} names - Override names to delete.
 */
function removeOverrides(pkg, names) {
  for (const name of names) {
    delete pkg.overrides[name];
  }
  if (Object.keys(pkg.overrides).length === 0) {
    delete pkg.overrides;
  }
}

/**
 * Serialize a package object the way package.json is written on disk.
 * @param {object} pkg - Package object.
 * @returns {string} Two-space JSON with a trailing newline.
 */
function serializePackage(pkg) {
  return `${JSON.stringify(pkg, null, 2)}\n`;
}

/**
 * Build the trial that installs and audits the repository's packages with
 * selected overrides removed.
 * @param {{ pkg: object, rootDir: string, python: string, execSyncImpl: typeof execSync }} deps
 *   Base package, repository root, audit interpreter, and injectable exec.
 * @returns {(names: string[]) => { advisories: string[], affected: string[] } | null}
 *   Trial that lists the advisories and the affected copies. It returns null when
 *   npm reports a dependency conflict, and throws when it cannot judge the trial.
 */
function makeTrial({ pkg, rootDir, python, execSyncImpl }) {
  return (names) => {
    const tmp = mkdtempSync(join(tmpdir(), "override-check-"));
    try {
      const trialPkg = structuredClone(pkg);
      removeOverrides(trialPkg, names);
      writeFileSync(join(tmp, "package.json"), serializePackage(trialPkg));
      // Starting from the lockfile tests the versions the repository installs.
      const lockPath = join(tmp, "package-lock.json");
      copyFileSync(join(rootDir, "package-lock.json"), lockPath);
      copyFileSync(join(rootDir, ".npmrc"), join(tmp, ".npmrc"));

      try {
        execSyncImpl(INSTALL_COMMAND, { cwd: tmp, stdio: "pipe", timeout: 120_000 });
      } catch (err) {
        if (names.length > 0 && /npm (?:error|ERR!) code ERESOLVE/u.test(String(err.stderr))) {
          return null;
        }
        throw err;
      }

      const output = execSyncImpl(`"${python}" -m scripts.ci.run_npm_audit --findings-json`, {
        cwd: tmp,
        stdio: "pipe",
        timeout: 180_000,
        env: { ...process.env, PYTHONPATH: rootDir },
      });
      const findings = Object.entries(JSON.parse(output.toString()));
      const { packages } = JSON.parse(readFileSync(lockPath, "utf-8"));
      const copy = (path) => `${path}@${packages[path].version} ${packages[path].resolved}`;
      return {
        advisories: findings.map(([advisory]) => advisory),
        affected: findings.flatMap(([advisory, paths]) => [
          advisory,
          ...paths.map((path) => `${advisory} ${copy(path)}`),
        ]),
      };
    } finally {
      rmSync(tmp, { recursive: true, force: true });
    }
  };
}

/**
 * Sort the overrides into those that can go and those that must stay. Logs the
 * advisories npm reports anyway, then one line per override.
 * @param {string[]} names - Override names to judge.
 * @param {ReturnType<typeof makeTrial>} trial - Install and audit trial.
 * @param {Console} consoleObj - Logger.
 * @returns {{ removable: string[], needed: string[] }} Names that can go and names that must stay.
 */
function classifyOverrides(names, trial, consoleObj) {
  const baseline = trial([]);
  if (baseline.advisories.length > 0) {
    consoleObj.log("npm audit reports these advisories with every override in place. They keep an");
    consoleObj.log("override only when removing it adds affected copies:");
    consoleObj.log(`${baseline.advisories.map((advisory) => `  ${advisory}`).join("\n")}\n`);
  }

  const removable = [];
  const needed = [];
  for (const name of names) {
    // Each trial also leaves out the overrides already found stale, because two
    // can each be stale only while the other is in place.
    const result = trial([...removable, name]);
    if (result?.affected.every((entry) => baseline.affected.includes(entry))) {
      consoleObj.log(`  ${name}: no longer needed`);
      removable.push(name);
    } else {
      const reason = result ? "audit failure" : "peer dependency conflict";
      consoleObj.log(`  ${name}: still needed (${reason})`);
      needed.push(name);
    }
  }
  return { removable, needed };
}

/**
 * Run the override staleness check and return a process exit code.
 * @param {{
 *   argv?: string[],
 *   rootDir?: string,
 *   python?: string,
 *   execSyncImpl?: typeof execSync,
 *   consoleObj?: Console
 * }} [deps={}] - Injectable argv, repository root, interpreter, exec, and console.
 * @returns {number} Process exit code (0 success, 1 stale without --fix or not evaluated).
 */
export function runOverrideCheck({
  argv = process.argv,
  rootDir = DEFAULT_ROOT_DIR,
  python = process.env.AUDIT_PYTHON ?? "python3",
  execSyncImpl = execSync,
  consoleObj = console,
} = {}) {
  const pkgPath = join(rootDir, "package.json");
  const pkg = JSON.parse(readFileSync(pkgPath, "utf-8"));
  const overrides = pkg.overrides ?? {};
  const names = Object.keys(overrides);

  if (names.length === 0) {
    consoleObj.log("No overrides in package.json. Nothing to check.");
    return 0;
  }

  consoleObj.log(`Found ${names.length} override(s):\n`);
  for (const [name, value] of Object.entries(overrides)) {
    const display = typeof value === "string" ? value : JSON.stringify(value);
    consoleObj.log(`  ${name}: ${display}`);
  }
  consoleObj.log("\nTesting whether they are still needed...\n");

  // Trials run in a temporary directory, so a relative interpreter path such as
  // .venv/bin/python is resolved first. A bare name is looked up on PATH.
  const auditPython = python.includes("/") ? resolve(rootDir, python) : python;
  let result;
  try {
    result = classifyOverrides(
      names,
      makeTrial({ pkg, rootDir, python: auditPython, execSyncImpl }),
      consoleObj,
    );
  } catch (err) {
    consoleObj.error("Unable to evaluate overrides because npm install or the npm audit failed.");
    consoleObj.error(String(err.stderr ?? err.message).trim());
    return 1;
  }

  const { removable, needed } = result;
  consoleObj.log("");
  if (removable.length === 0) {
    consoleObj.log("All overrides are still needed.");
    return 0;
  }

  consoleObj.log(`${removable.length} override(s) can be removed: ${removable.join(", ")}`);
  consoleObj.log(`${needed.length} override(s) still needed: ${needed.join(", ") || "none"}`);

  if (argv.includes("--fix")) {
    removeOverrides(pkg, removable);
    writeFileSync(pkgPath, serializePackage(pkg));
    consoleObj.log("Updating lockfile...");
    execSyncImpl(INSTALL_COMMAND, { cwd: rootDir, stdio: "inherit" });
    consoleObj.log("Done.");
    return 0;
  }

  consoleObj.log("\nRun with --fix to remove them automatically.");
  return 1;
}

if (
  typeof process.argv[1] === "string" &&
  import.meta.url === pathToFileURL(process.argv[1]).href
) {
  process.exit(runOverrideCheck());
}
