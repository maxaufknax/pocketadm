// Lint for the web app. It is plain scripts without a build step, so nothing
// else would notice a call to a function that no longer exists. The files share
// one global scope: every top-level name of one is known to all others.
import { readdirSync, readFileSync } from "node:fs";

const dir = new URL("./web/", import.meta.url);
const shared = {}, home = {};
for (const file of readdirSync(dir).filter((f) => f.endsWith(".js"))) {
  const text = readFileSync(new URL(file, dir), "utf8");
  if (file === "sw.js") continue;             // runs on its own
  for (const [, name] of text.matchAll(/^(?:async )?(?:function\*?|const|let|var|class) ([\w$]+)/gm)) {
    // two files declaring the same name: the second one does not even start
    if (home[name]) throw new Error(`${name} is declared in ${home[name]} and in ${file}`);
    home[name] = file;
    shared[name] = "writable";
  }
}
const browser = `window document location history navigator localStorage sessionStorage fetch console
  setTimeout clearTimeout setInterval clearInterval requestAnimationFrame cancelAnimationFrame
  getComputedStyle matchMedia Event CustomEvent WebSocket URL URLSearchParams Blob File FileReader FormData
  Headers Response Request AbortController TextDecoder TextEncoder ResizeObserver MutationObserver
  IntersectionObserver Node Element HTMLElement HTMLInputElement Image Notification DOMParser XMLHttpRequest
  crypto performance caches self clients screen innerHeight innerWidth btoa atob queueMicrotask structuredClone
  Terminal FitAddon jsQR BarcodeDetector CSS alert confirm prompt CompositionEvent InputEvent KeyboardEvent
  DataTransfer Option Audio Worker NodeFilter`.split(/\s+/);

export default [{
  files: ["web/*.js"],
  languageOptions: {
    ecmaVersion: 2023, sourceType: "script",
    globals: { ...Object.fromEntries(browser.map((n) => [n, "readonly"])), ...shared },
  },
  rules: {
    "no-undef": "error",
    "no-dupe-keys": "error",
    "no-dupe-args": "error",
    "no-unreachable": "error",
    "no-const-assign": "error",
    "no-func-assign": "off",
    "no-self-assign": "error",
    "no-unsafe-negation": "error",
    "use-isnan": "error",
    "valid-typeof": "error",
    // these freeze the page and look like the browser's, not the app's
    "no-restricted-globals": ["error", "alert", "confirm", "prompt"],
  },
}];
