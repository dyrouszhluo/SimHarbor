// A known failure wins. Passing needs positive evidence from both checks.
function combined(trace, visual) {
  if (trace === 'failed' || visual === 'failed') return 'failed'
  return trace === 'passed' && visual === 'passed' ? 'passed' : 'inconclusive'
}

function summarize(pair, limit) {
  const valid = pair?.states.filter((s) => s.score != null) ?? []
  const count = valid.length
  const over = valid.filter((s) => !s.issue && s.score > limit).length
  const uncertain = valid.filter((s) => s.issue).length
  const complete =
    count > 0 &&
    !uncertain &&
    count === pair.states.length &&
    [pair.a, pair.b].every((i) => valid.at(-1).indices[i] !== valid[0].indices[i])
  return {
    outcome: over ? 'failed' : complete ? 'passed' : 'inconclusive',
    count,
    over,
    uncertain,
    peak: count ? (pair.peak?.score ?? 0) : null,
  }
}

export function judgeScreens(report, analysis) {
  const { limit, mode, region, normalized, durationMs, results, sources = [], status } = analysis
  const keys = sources.map((s) => s.key)
  const pairs = report.pairs.map((pair) => {
    const match = results?.pairs.find(
      ({ a, b }) => pair.platforms.includes(keys[a]) && pair.platforms.includes(keys[b]),
    )
    const visual = summarize(match, limit)
    return { ...pair, traceOutcome: pair.outcome, visual, outcome: combined(pair.outcome, visual.outcome) }
  })
  const outcome = pairs.some((p) => p.visual.outcome === 'failed')
    ? 'failed'
    : pairs.every((p) => p.visual.outcome === 'passed')
      ? 'passed'
      : 'inconclusive'
  const states =
    results?.all.states.map(({ at, indices, score, a, b, timing, issue, trusted }) => ({
      at,
      score: score ?? null,
      issue,
      trustedScore: trusted?.score ?? null,
      trustedPlatforms: trusted ? [keys[trusted.a], keys[trusted.b]] : [],
      platforms: score == null ? [] : [keys[a], keys[b]],
      frames: Object.fromEntries(
        indices.flatMap((index, i) =>
          index < 0
            ? []
            : [[keys[i], { ...timing?.[i], number: index + 1, ptsMs: sources[i].movie.ptsMs[index] }]],
        ),
      ),
    })) ?? []
  const reason =
    status === 'decode'
      ? 'decode'
      : keys.length < 3
        ? 'missing'
        : !states.some((s) => s.score != null)
          ? 'no-overlap'
          : pairs.some((p) => p.visual.uncertain)
            ? 'timing'
            : pairs.some((p) => p.visual.count !== states.length || p.visual.outcome === 'inconclusive')
              ? 'incomplete'
              : undefined
  const visual = {
    outcome,
    limit,
    mode,
    region,
    normalized,
    durationMs,
    grid: results?.grid ?? null,
    qualityLimits: results?.qualityLimits,
    sync: Object.fromEntries(
      sources.map(({ key, movie, adjustment }) => [
        key,
        { offsetMs: movie.offsetMs, uncertaintyMs: movie.uncertaintyMs, adjustmentMs: adjustment },
      ]),
    ),
    states,
    shots: [],
    reason,
  }
  return {
    ...report,
    traceOutcome: report.outcome,
    visual,
    pairs,
    outcome: combined(report.outcome, outcome),
  }
}
