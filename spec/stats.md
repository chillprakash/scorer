# How Scorer counts

Every number Scorer gives comes from these rules, applied to Cricsheet
ball-by-ball data. The reference SQL for the golden set and the views the
agent queries both follow them; `tests/test_stats.py` checks them against
hand-counted matches.

## Scope of a stat

- Super overs are left out of every batting, bowling and team total.
- A match counts once even when it has several innings for a team (Tests).
- Men's and women's cricket are never mixed unless the question asks.
- "International" means `team_type = 'international'`; T20 internationals
  are `match_type` `T20` with `team_type` `international` (Cricsheet also
  uses `IT20` for some non-ICC internationals; they are included).

## Batting

| Stat | Rule |
|---|---|
| Runs | sum of `runs.batter` |
| Balls faced | deliveries faced that are not wides (no-balls count as faced) |
| Strike rate | 100 x runs / balls faced, one decimal |
| Fours, sixes | `runs.batter` = 4 or 6 on a delivery whose `non_boundary` flag is not set |
| Innings | innings where the player batted (faced a ball or was dismissed) |
| Dismissals | times the player was `player_out`, any kind except `retired hurt` and `retired not out` |
| Average | runs / dismissals, two decimals; no average when never dismissed |
| 50s, 100s | innings scores 50-99, 100+ |

## Bowling

| Stat | Rule |
|---|---|
| Legal balls | deliveries without a wide or a no-ball |
| Overs | legal balls / 6, shown as `O.B` (e.g. 23.4) |
| Runs conceded | `runs.total` minus byes, leg byes and penalty runs |
| Wickets | dismissals credited to the bowler: bowled, caught, caught and bowled, lbw, stumped, hit wicket |
| Economy | runs conceded / (legal balls / 6), two decimals |
| Bowling average | runs conceded / wickets, two decimals |
| Bowling strike rate | legal balls / wickets, one decimal |
| Dot balls | legal balls with `runs.total` = 0 |

## Teams and matches

| Stat | Rule |
|---|---|
| Win | `outcome.winner` = team; ties and no results are not wins |
| Matches | every match the team played, including no results |
| Win % | wins / (matches - no results), one decimal |
| Team total | sum of `runs.total` in that innings |

## What the data does not have

Scorer must say so rather than guess:

- bowling style (pace, spin, left-arm), batting hand, playing role;
- ball speed, line and length, shot type, wagon wheel, field positions;
- player age, birth date, nationality (the register has ids and names only);
- matches Cricsheet does not cover (see the coverage table), and matches
  involving the Afghanistan men's team, which Cricsheet withholds.
