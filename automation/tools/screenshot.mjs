// usage: node tools/screenshot.mjs <url> <out.png> [tab] [dark]   (dev helper: verify UI changes)
import { chromium } from "playwright-core";
const [url, out, tab, theme] = process.argv.slice(2);
const b = await chromium.launch({ executablePath: process.env.BROWSER_PATH || "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser", headless: true });
const p = await b.newPage({ viewport: { width: 1400, height: 1000 }, colorScheme: theme === "dark" ? "dark" : "light" });
await p.goto(url); await p.waitForSelector("#nw:not(:empty)"); await p.waitForTimeout(800);
if (tab) { await p.click(`#tabs [data-tab="${tab}"]`); await p.waitForTimeout(500); }
await p.screenshot({ path: out, fullPage: true }); await b.close();
