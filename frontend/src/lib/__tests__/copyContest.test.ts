import { describe, expect, it } from "vitest";

import { answerContest, showInContest, startContest } from "@/lib/copyContest";

const five = ["a", "b", "c", "d", "e"];

describe("copy contest", () => {
  it("puts the favourite on the left whichever way round it was named", () => {
    expect(startContest(["a", "b"], "b")).toMatchObject({ best: "b", challenger: "a" });
    expect(startContest(["a", "b"], "a")).toMatchObject({ best: "a", challenger: "b" });
    expect(startContest(["a", "b"], null)).toMatchObject({ best: "a", challenger: "b" });
  });

  it("finds the best of five in four comparisons, and never repeats one", () => {
    let contest = startContest(["a", "b"], null);
    const seen: string[] = [];
    for (let round = 0; round < 4; round += 1) {
      seen.push([contest.best, contest.challenger].sort().join());
      // Later letters are better here.
      contest = answerContest(
        contest,
        five,
        contest.best > contest.challenger ? contest.best : contest.challenger,
      );
    }
    expect(contest.best).toBe("e");
    expect(contest.compared.size).toBe(4);
    expect(new Set(seen).size).toBe(4);
  });

  it("lets a copy that lost be shown again and win after all", () => {
    let contest = startContest(["a", "b"], "a");
    contest = answerContest(contest, five, "a");
    expect(contest).toMatchObject({ best: "a", challenger: "c" });
    contest = answerContest(showInContest(contest, "b"), five, "b");
    expect(contest).toMatchObject({ best: "b", challenger: "c" });
    expect([...contest.compared]).toEqual(["a"]);
  });

  it("keeps the last pair on screen once every copy was compared", () => {
    const done = answerContest(startContest(["a", "b"], "a"), ["a", "b"], "b");
    expect(done).toMatchObject({ best: "b", challenger: "a" });
    expect(answerContest(done, ["a", "b"], "a")).toMatchObject({ best: "a", challenger: "b" });
  });

  it("ignores showing the best copy against itself", () => {
    const contest = startContest(["a", "b"], "a");
    expect(showInContest(contest, "a")).toBe(contest);
  });
});
