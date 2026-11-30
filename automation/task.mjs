// Brave automation runner for sites that have no email/API feed (e.g. Precize valuations, PPF balance on bank portal).
//
//   node automation/task.mjs login <url>        opens a visible Brave window with the automation profile; sign in once,
//                                            close the window -> the session cookies persist for headless runs.
//   node automation/task.mjs run <taskfile.mjs> runs a task headless with that profile.
//
// A task file exports:  export default async function (page, { setManualPrice, log }) { ... }
// It uses a dedicated profile (automation/profile), never your everyday Brave profile, so it can run while Brave is open.
import { chromium } from "playwright-core";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.dirname(HERE);
const BRAVE = process.env.BROWSER_PATH || "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser";   // any Chromium browser works
const PROFILE = path.join(HERE, "profile");
const [mode, arg] = process.argv.slice(2);

const ctx = await chromium.launchPersistentContext(PROFILE, {
  executablePath: BRAVE, headless: mode !== "login", viewport: { width: 1280, height: 900 },
});
const page = ctx.pages()[0] || await ctx.newPage();

if (mode === "login") {
  await page.goto(arg || "about:blank");
  console.log("Sign in, then close the window.");
  await new Promise(r => ctx.on("close", r));
} else if (mode === "run") {
  const cfgPath = path.join(ROOT, "config.json");
  const helpers = {
    log: (...a) => console.log(new Date().toISOString(), ...a),
    // writes a price into config.json manual_prices (picked up by the next 5-minute tick)
    setManualPrice(asset, price) {
      const c = JSON.parse(fs.readFileSync(cfgPath, "utf8"));
      c.manual_prices[asset] = Number(price);
      fs.writeFileSync(cfgPath, JSON.stringify(c, null, 2));
    },
  };
  const mod = await import(pathToFileURL(path.resolve(arg)).href);
  try { await mod.default(page, helpers); }
  catch (e) { await page.screenshot({ path: path.join(ROOT, "logs", `task-fail-${Date.now()}.png`) }); throw e; }
  finally { await ctx.close(); }
} else {
  console.log("usage: node browser/task.mjs login <url> | run <taskfile.mjs>");
  await ctx.close();
}
