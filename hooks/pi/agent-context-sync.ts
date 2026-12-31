// managed-by: agent-context
// schema-version: 1
// generated-by: agent-context-mcp-server
// Do not remove the top managed-by marker if you want agent-context installer to manage this file.

import { spawn } from "node:child_process";

export interface PiToolResultEvent {
  toolName?: string;
}

export interface PiExtensionAPI {
  on(event: string, handler: (event?: PiToolResultEvent) => void): void;
}

const AC_PYTHON: string = __AC_PYTHON__;
const AC_PYTHONPATH: string = __AC_PYTHONPATH__;
const AC_CONFIG_DIR: string = __AC_CONFIG_DIR__;
const AC_LOCAL_CONFIG: string = __AC_LOCAL_CONFIG__;

const MUTATING_TOOLS: ReadonlySet<string> = new Set([
  "write",
  "edit",
  "notebook_edit",
  "notebookedit",
]);

export function isReadOnlyMode(
  env: NodeJS.ProcessEnv = process.env,
  argv: readonly string[] = process.argv,
): boolean {
  if (env.WORKFLOW_READONLY === "1") {
    return true;
  }
  if (argv.includes("--no-session")) {
    return true;
  }
  return false;
}

export function triggerReconcile(
  env: NodeJS.ProcessEnv = process.env,
  argv: readonly string[] = process.argv,
): boolean {
  if (isReadOnlyMode(env, argv)) {
    return false;
  }
  try {
    const overrideBin = typeof env.AGENT_CONTEXT_BIN === "string"
      ? env.AGENT_CONTEXT_BIN.trim()
      : "";
    const command = overrideBin || AC_PYTHON;
    const args = overrideBin
      ? [
          "reconcile",
          "--config-dir",
          AC_CONFIG_DIR,
          "--local-config",
          AC_LOCAL_CONFIG,
        ]
      : [
          "-B",
          "-m",
          "agent_context.cli",
          "reconcile",
          "--config-dir",
          AC_CONFIG_DIR,
          "--local-config",
          AC_LOCAL_CONFIG,
        ];
    const spawnEnv: NodeJS.ProcessEnv = { ...env };
    if (!overrideBin && AC_PYTHONPATH) {
      spawnEnv.PYTHONPATH = spawnEnv.PYTHONPATH
        ? `${AC_PYTHONPATH}:${spawnEnv.PYTHONPATH}`
        : AC_PYTHONPATH;
    }
    const child = spawn(command, args, {
      detached: true,
      stdio: "ignore",
      env: spawnEnv,
      windowsHide: true,
    });
    child.on("error", () => {
      // Ignore background spawn failures so Pi is never disrupted.
    });
    child.unref();
    return true;
  } catch {
    return false;
  }
}

export default function agentContextSync(pi: PiExtensionAPI): void {
  if (!pi || typeof pi.on !== "function") {
    return;
  }
  pi.on("session_start", () => {
    triggerReconcile();
  });
  pi.on("turn_end", () => {
    triggerReconcile();
  });
  pi.on("tool_result", (event?: PiToolResultEvent) => {
    const toolName = typeof event?.toolName === "string"
      ? event.toolName.toLowerCase()
      : "";
    if (!toolName || MUTATING_TOOLS.has(toolName)) {
      triggerReconcile();
    }
  });
}
