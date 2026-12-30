/** Made-up contributions, the same on every run. */
export function sampleData(weeks = 52, maxLevel = 4) {
  let state = 7;
  const level = () => {
    state = (state * 1103515245 + 12345) % 2147483648;
    return Math.floor((state / 2147483648) * (maxLevel + 1));
  };
  return {
    username: "octocat",
    total_contributions: weeks,
    weeks: Array.from({ length: weeks }, () => ({
      days: Array.from({ length: 7 }, () => {
        const value = level();
        return { date: "2026-01-01", count: value, level: value };
      }),
    })),
  };
}
