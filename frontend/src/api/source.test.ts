import { describe, expect, it } from "vitest";
import { chooseSource } from "./source";

describe("data source selection (C1)", () => {
  it("production builds never default to mock", () => {
    expect(chooseSource({ param: null, dev: false })).toBe("http");
    expect(chooseSource({ param: null, dev: false, env: "mock" })).toBe("http");
    expect(chooseSource({ param: "anything", dev: false })).toBe("http");
  });
  it("mock only with an explicit ?data=mock in production", () => {
    expect(chooseSource({ param: "mock", dev: false })).toBe("mock");
  });
  it("dev server defaults to mock unless told otherwise", () => {
    expect(chooseSource({ param: null, dev: true })).toBe("mock");
    expect(chooseSource({ param: null, dev: true, env: "http" })).toBe("http");
    expect(chooseSource({ param: "http", dev: true })).toBe("http");
  });
});
