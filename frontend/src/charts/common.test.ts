import { describe, expect, it } from "vitest";
import { scaleLinear } from "d3-scale";
import { inr } from "../lib/format";
import { moneyMax, padDomain, uniqueTicks } from "./common";

describe("degenerate chart domains", () => {
  it("an all-zero money series still gets a sane axis", () => {
    expect(moneyMax(0)).toBe(1000);
    expect(moneyMax(NaN)).toBe(1000);
    expect(moneyMax(250000)).toBe(250000);
  });
  it("tick labels never repeat", () => {
    const y = scaleLinear().domain([0, 1.05]).nice(4);      // what an all-zero chart used to produce
    const labels = uniqueTicks(y.ticks(4), t => inr(t, 1)).map(t => inr(t, 1));
    expect(new Set(labels).size).toBe(labels.length);
    const sane = scaleLinear().domain([0, moneyMax(0)]).nice(4);
    const l2 = uniqueTicks(sane.ticks(4), t => inr(t, 1)).map(t => inr(t, 1));
    expect(new Set(l2).size).toBe(l2.length);
    expect(l2.length).toBeGreaterThan(2);
  });
  it("a flat series gets a visible domain", () => {
    const [lo, hi] = padDomain(100, 100);
    expect(hi).toBeGreaterThan(lo);
    expect(padDomain(0, 0)[1]).toBeGreaterThan(0);
  });
});
