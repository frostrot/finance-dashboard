// usage: node tools/console-errors.mjs <url>   (dev helper: prints page JS errors; silent = clean)
import { chromium } from "playwright-core";
const b = await chromium.launch({ executablePath: process.env.BROWSER_PATH || "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser", headless: true });
const p = await b.newPage();
p.on("pageerror", e => console.log("PAGEERROR", e.message, e.stack?.split("\n")[1]));
p.on("console", m => m.type()==="error" && console.log("CONSOLE", m.text()));
await p.goto(process.argv[2]); await p.waitForTimeout(2500);
await p.evaluate(() => { try { render(); } catch (e) { console.error(e.message + " @ " + e.stack.split("\n")[1]); } });
await p.waitForTimeout(300); await b.close();
