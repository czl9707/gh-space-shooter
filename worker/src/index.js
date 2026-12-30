// Looks up a GitHub user's contribution calendar, keeping the API token private.
// Everything else in the web app runs in the visitor's browser.

const GITHUB_API_URL = "https://api.github.com/graphql";
const NUM_WEEKS = 52; // Keep in step with gh_space_shooter/constants.py.
const CACHE_SECONDS = 3600;
const USERNAME = /^[a-z\d](?:[a-z\d_-]{0,98}[a-z\d])?$/i;
const LEVELS = {
  NONE: 0,
  FIRST_QUARTILE: 1,
  SECOND_QUARTILE: 2,
  THIRD_QUARTILE: 3,
  FOURTH_QUARTILE: 4,
};
const QUERY = `query($username: String!) {
  user(login: $username) {
    contributionsCollection {
      contributionCalendar {
        totalContributions
        weeks { contributionDays { date contributionCount contributionLevel } }
      }
    }
  }
}`;

function reply(env, status, body, cacheControl = "no-store") {
  return Response.json(body, {
    status,
    headers: {
      "Access-Control-Allow-Origin": env.ALLOWED_ORIGIN,
      "Cache-Control": cacheControl,
      "X-Content-Type-Options": "nosniff",
    },
  });
}

/** Convert GitHub's calendar to the ContributionData shape the renderer expects. */
function toContributionData(username, calendar) {
  return {
    username,
    total_contributions: calendar.totalContributions,
    weeks: calendar.weeks.slice(-NUM_WEEKS).map((week) => ({
      days: week.contributionDays.map((day) => ({
        date: day.date,
        count: day.contributionCount,
        level: LEVELS[day.contributionLevel] ?? 0,
      })),
    })),
  };
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname !== "/contributions") {
      return reply(env, 404, { error: "Not found" });
    }
    if (request.method !== "GET") {
      return reply(env, 405, { error: "Only GET is supported" });
    }

    const username = (url.searchParams.get("username") ?? "").trim();
    if (!USERNAME.test(username)) {
      return reply(env, 400, { error: "Enter a valid GitHub username" });
    }

    const visitor = request.headers.get("CF-Connecting-IP") ?? "unknown";
    const { success } = await env.RATE_LIMITER.limit({ key: visitor });
    if (!success) {
      return reply(env, 429, { error: "Too many requests. Try again in a minute." });
    }

    if (!env.GH_TOKEN) {
      console.error("The GH_TOKEN secret is not set");
      return reply(env, 500, { error: "The contribution service is not set up yet" });
    }

    let result;
    try {
      const response = await fetch(GITHUB_API_URL, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${env.GH_TOKEN}`,
          "Content-Type": "application/json",
          "User-Agent": "gh-space-shooter",
        },
        body: JSON.stringify({ query: QUERY, variables: { username } }),
        signal: AbortSignal.timeout(15_000),
      });
      if (!response.ok) throw new Error(`GitHub answered ${response.status}`);
      result = await response.json();
    } catch (error) {
      console.error("GitHub request failed:", error.message);
      return reply(env, 502, { error: "GitHub could not be reached. Try again later." });
    }

    // An unknown user also comes back with an error entry, so look for that first.
    if (result.errors?.some((error) => error.type === "NOT_FOUND")) {
      return reply(env, 404, { error: `GitHub user '${username}' was not found` });
    }
    const calendar = result.data?.user?.contributionsCollection?.contributionCalendar;
    if (result.errors || !calendar) {
      console.error("Unexpected GitHub reply:", JSON.stringify(result.errors ?? null));
      return reply(env, 502, { error: "GitHub could not provide this graph. Try again later." });
    }

    return reply(
      env,
      200,
      toContributionData(username, calendar),
      `public, max-age=${CACHE_SECONDS}`,
    );
  },
};
