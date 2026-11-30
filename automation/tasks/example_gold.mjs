// Example task: reads the IBJA 999 gold rate through Brave. Copy this pattern for Precize etc.
export default async function (page, { log }) {
  await page.goto("https://ibjarates.com/", { waitUntil: "domcontentloaded" });
  const rate = await page.textContent("#GoldRatesCompare999");
  log("IBJA 999 gold, INR/gram:", rate.trim());
}
