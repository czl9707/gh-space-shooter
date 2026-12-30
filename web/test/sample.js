/**
 * Made-up contributions, the same on every run.
 * @param quiet share of days without any, and also cuts the last week short
 */
export function sampleData(weeks = 52, maxLevel = 4, { seed = 7, quiet = 0 } = {}) {
  let state = seed;
  const random = () => {
    state = (state * 1103515245 + 12345) % 2147483648;
    return state / 2147483648;
  };
  const level = () => {
    if (quiet && random() < quiet) return 0;
    return Math.floor(random() * (maxLevel + 1));
  };
  return {
    username: "octocat",
    total_contributions: weeks,
    weeks: Array.from({ length: weeks }, (_, week) => ({
      days: Array.from({ length: quiet && week === weeks - 1 ? 3 : 7 }, () => {
        const value = level();
        return { date: "2026-01-01", count: value, level: value };
      }),
    })),
  };
}

/** Graphs that differ in size, activity and gaps, including the extremes. */
export function* sampleGraphs(count, firstSeed = 1) {
  yield sampleData(1, 0);
  yield sampleData(1, 1);
  yield sampleData();
  for (let i = 3; i < count; i++) {
    const quiet = [0, 0.5, 0.8, 0.97][i % 4];
    const weeks = i % 5 ? 52 : 1 + ((i * 7) % 51);
    yield sampleData(weeks, 1 + (i % 4), { seed: firstSeed + i, quiet });
  }
}
