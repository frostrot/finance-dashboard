// usage: node tools/screenshot.mjs <url> <out.png> [tab|/path] [dark]   (dev helper: verify UI changes)
//   tab: overview | invest | cash | accounts | activity | health, or a route such as /cashflow?month=2025-01
//   VIEWPORT=390x844 for a phone-sized screenshot (default 1400x1000)
import { chromium } from "playwright-core";
const [url, out, tab, theme] = process.argv.slice(2);
const [w, h] = (process.env.VIEWPORT || "1400x1000").split("x").map(Number);
const b = await chromium.launch({ executablePath: process.env.BROWSER_PATH || "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser", headless: true });
const p = await b.newPage({ viewport: { width: w, height: h }, colorScheme: theme === "dark" ? "dark" : "light", deviceScaleFactor: w < 600 ? 2 : 1 });
const target = tab && tab.startsWith("/") ? new URL(tab, url).href : url;
await p.goto(target);
// the page itself, not its loading screen (a data problem still gets its picture after 20 s)
await p.waitForFunction(() => document.querySelector("#main") && !document.querySelector(".boot, .loading"), null, { timeout: 20000 }).catch(() => {});
await p.waitForLoadState("networkidle").catch(() => {}); await p.waitForTimeout(900);
if (tab && !tab.startsWith("/")) { await p.click(`[data-tab="${tab}"]:visible`); await p.waitForSelector("#main"); await p.waitForTimeout(900); }
// reveal-on-scroll sections: scroll through once so everything has entered before the full-page capture
await p.evaluate(async () => { for (let y = 0; y < document.body.scrollHeight; y += 500) { scrollTo(0, y); await new Promise(r => setTimeout(r, 60)); } scrollTo(0, 0); });
await p.waitForTimeout(700);
await p.screenshot({ path: out, fullPage: true }); await b.close();
