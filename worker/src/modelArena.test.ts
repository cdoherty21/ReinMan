import { expect, test } from "vitest";
import { nextLearningCheck } from "./modelArena";

test("challenge countdown uses the existing daily and Monday UTC dispatches", () => {
  expect(nextLearningCheck(new Date("2026-12-04T10:51:00Z"))).toBe("2026-12-04T10:53:00.000Z");
  expect(nextLearningCheck(new Date("2026-12-04T10:54:00Z"))).toBe("2026-12-05T10:53:00.000Z");
  expect(nextLearningCheck(new Date("2026-12-06T22:00:00Z"))).toBe("2026-12-07T09:20:00.000Z");
  expect(nextLearningCheck(new Date("2026-12-07T09:21:00Z"))).toBe("2026-12-07T10:53:00.000Z");
});
