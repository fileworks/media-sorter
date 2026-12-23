/**
 * Finding the best of three or more copies, two at a time.
 *
 * The best copy so far stays on the left and meets every other copy once, so
 * five copies take four comparisons instead of the ten possible pairs. Paths
 * identify the copies: a background refresh may give a file a new member id.
 */
export interface CopyContest {
  best: string;
  challenger: string;
  /** Copies that already lost against the best one. */
  compared: ReadonlySet<string>;
}

/** Open with the copy already in the running on the left. */
export function startContest(
  pair: readonly [string, string],
  favourite: string | null,
): CopyContest {
  const [first, second] = pair;
  return favourite === second
    ? { best: second, challenger: first, compared: new Set() }
    : { best: first, challenger: second, compared: new Set() };
}

/** `winner` is better: keep it on the left and bring in the next open copy. */
export function answerContest(
  contest: CopyContest,
  members: readonly string[],
  winner: string,
): CopyContest {
  const loser = winner === contest.best ? contest.challenger : contest.best;
  const compared = new Set(contest.compared).add(loser);
  compared.delete(winner);
  const next = members.find((path) => path !== winner && !compared.has(path));
  return { best: winner, challenger: next ?? loser, compared };
}

/** Put any other copy on the right, also one that was compared before. */
export function showInContest(contest: CopyContest, path: string): CopyContest {
  return path === contest.best ? contest : { ...contest, challenger: path };
}
