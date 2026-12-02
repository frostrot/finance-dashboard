// usage: node tools/console-errors.mjs <url>   (dev helper: prints page JS errors on every page; silent = clean)
import { chromium } from "playwright-core";
const b = await chromium.launch({ executablePath: process.env.BROWSER_PATH || "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser", headless: true });
const p = await b.newPage();
p.on("pageerror", e => console.log("PAGEERROR", p.url(), e.message, e.stack?.split("\n")[1]));
p.on("console", m => m.type() === "error" && console.log("CONSOLE", p.url(), m.text()));
await p.goto(process.argv[2]); await p.waitForTimeout(2000);
for (const tab of ["invest", "cash", "accounts", "activity", "health", "overview"]) {
  const link = p.locator(`[data-tab="${tab}"]:visible`).first();
  if (await link.count()) { await link.click(); await p.waitForTimeout(1200); }
}
await p.evaluate(() => { try { window.render?.(); } catch (e) { console.error(e.message + " @ " + e.stack.split("\n")[1]); } });
await p.waitForTimeout(500); await b.close();
