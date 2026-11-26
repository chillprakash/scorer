-- The views the agent queries. They apply spec/stats.md so the model does not
-- have to remember that wides are not balls faced or that run outs are not a
-- bowler's wickets. Rebuilt after every ingest (materialized for speed).

drop materialized view if exists bat_innings cascade;
drop materialized view if exists bowl_innings cascade;
drop materialized view if exists match_summary cascade;
drop materialized view if exists dismissals cascade;
drop view if exists balls cascade;

-- One row per match: what a fan means by "the match".
create materialized view match_summary as
select m.match_id, m.start_date, extract(year from m.start_date)::int as year, m.season, case when m.team_type = 'international' and m.match_type in ('T20', 'IT20') then 'T20I' when m.match_type = 'IT20' then 'T20' else m.match_type end as format, m.match_type, m.gender, m.team_type,
       m.event_name, m.event_stage, m.match_number, m.venue, m.city,
       m.team1, m.team2, m.toss_winner, m.toss_decision,
       m.winner, m.result, m.won_by_runs, m.won_by_wickets, m.won_by_innings, m.method, m.eliminator,
       m.player_of_match
from matches m;
create unique index on match_summary (match_id);
create index on match_summary (event_name, year);

-- One row per player per innings batted (super overs excluded).
create materialized view bat_innings as
with faced as (
  select d.match_id, d.innings_no, d.batter_id as person_id,
         sum(d.runs_batter)::int as runs,
         count(*) filter (where d.wides = 0)::int as balls,
         count(*) filter (where d.runs_batter = 4 and not d.non_boundary)::int as fours,
         count(*) filter (where d.runs_batter = 6 and not d.non_boundary)::int as sixes,
         min(d.seq) as first_seq
  from deliveries d join innings i using (match_id, innings_no)
  where not i.is_super_over
  group by 1, 2, 3
), outs as (
  select w.match_id, w.innings_no, w.player_out_id as person_id, min(w.kind) as how_out
  from wickets w join innings i using (match_id, innings_no)
  where not i.is_super_over and w.kind not in ('retired hurt', 'retired not out')
  group by 1, 2, 3
)
select coalesce(f.match_id, o.match_id) as match_id,
       coalesce(f.innings_no, o.innings_no) as innings_no,
       coalesce(f.person_id, o.person_id) as person_id,
       p.name as player,
       i.batting_team as team, i.bowling_team as opposition,
       coalesce(f.runs, 0) as runs, coalesce(f.balls, 0) as balls,
       coalesce(f.fours, 0) as fours, coalesce(f.sixes, 0) as sixes,
       (o.person_id is not null) as dismissed, o.how_out,
       m.start_date, extract(year from m.start_date)::int as year, m.season, case when m.team_type = 'international' and m.match_type in ('T20', 'IT20') then 'T20I' when m.match_type = 'IT20' then 'T20' else m.match_type end as format, m.match_type, m.gender, m.team_type, m.event_name, m.venue
from faced f
full join outs o on o.match_id = f.match_id and o.innings_no = f.innings_no and o.person_id = f.person_id
join innings i on i.match_id = coalesce(f.match_id, o.match_id) and i.innings_no = coalesce(f.innings_no, o.innings_no)
join matches m on m.match_id = i.match_id
join people p on p.person_id = coalesce(f.person_id, o.person_id);
create index on bat_innings (person_id);
create index on bat_innings (event_name, year);
create index on bat_innings (match_id);

-- One row per bowler per innings bowled (super overs excluded).
create materialized view bowl_innings as
with b as (
  select d.match_id, d.innings_no, d.bowler_id as person_id,
         count(*) filter (where d.wides = 0 and d.noballs = 0)::int as legal_balls,
         sum(d.runs_total - d.byes - d.legbyes - d.penalty)::int as runs_conceded,
         count(*) filter (where d.wides = 0 and d.noballs = 0 and d.runs_total = 0)::int as dots,
         sum(d.wides)::int as wides, sum(d.noballs)::int as noballs
  from deliveries d join innings i using (match_id, innings_no)
  where not i.is_super_over
  group by 1, 2, 3
), w as (
  select d.match_id, d.innings_no, d.bowler_id as person_id, count(*)::int as wickets
  from wickets w join deliveries d using (match_id, innings_no, seq)
  join innings i on i.match_id = d.match_id and i.innings_no = d.innings_no
  where w.bowler_credit and not i.is_super_over
  group by 1, 2, 3
)
select b.match_id, b.innings_no, b.person_id, p.name as player,
       i.bowling_team as team, i.batting_team as opposition,
       b.legal_balls, b.runs_conceded, coalesce(w.wickets, 0) as wickets, b.dots, b.wides, b.noballs,
       m.start_date, extract(year from m.start_date)::int as year, m.season, case when m.team_type = 'international' and m.match_type in ('T20', 'IT20') then 'T20I' when m.match_type = 'IT20' then 'T20' else m.match_type end as format, m.match_type, m.gender, m.team_type, m.event_name, m.venue
from b
left join w using (match_id, innings_no, person_id)
join innings i on i.match_id = b.match_id and i.innings_no = b.innings_no
join matches m on m.match_id = b.match_id
join people p on p.person_id = b.person_id;
create index on bowl_innings (person_id);
create index on bowl_innings (event_name, year);
create index on bowl_innings (match_id);

-- One row per dismissal credited to a bowler (no run outs, retirements or
-- obstructions), with the batter who was out: "how many times has X dismissed Y".
create materialized view dismissals as
select w.match_id, w.innings_no, w.seq, d.over_no, d.bowler_id, pb.name as bowler, w.player_out_id as batter_id,
       pa.name as batter, w.kind, w.fielder_ids,
       m.start_date, extract(year from m.start_date)::int as year, m.season, case when m.team_type = 'international' and m.match_type in ('T20', 'IT20') then 'T20I' when m.match_type = 'IT20' then 'T20' else m.match_type end as format, m.match_type, m.gender, m.team_type, m.event_name, m.venue
from wickets w
join deliveries d using (match_id, innings_no, seq)
join innings i on i.match_id = w.match_id and i.innings_no = w.innings_no
join matches m on m.match_id = w.match_id
join people pb on pb.person_id = d.bowler_id
join people pa on pa.person_id = w.player_out_id
where w.bowler_credit and not i.is_super_over;
create index on dismissals (bowler_id, batter_id);
create index on dismissals (batter_id);

-- Ball-level questions (phases, overs, a match's story): one row per delivery
-- with fan-style over numbers (the 20th over is over_number 20, ball 19.4 is
-- the 4th ball of it) and the dismissal on that ball, if any. Super overs excluded.
create view balls as
select d.match_id, d.innings_no, d.seq, d.over_no + 1 as over_number, d.ball_label,
       i.batting_team, i.bowling_team, d.batter_id, pb.name as batter, d.bowler_id, pw.name as bowler,
       d.runs_batter, d.runs_extras, d.runs_total, (d.wides = 0 and d.noballs = 0) as legal, (d.wides = 0) as faced,
       d.runs_total - d.byes - d.legbyes - d.penalty as bowler_runs,
       w.player_out_id as out_id, po.name as out_player, w.kind as out_kind, w.bowler_credit
from deliveries d
join innings i using (match_id, innings_no)
join people pb on pb.person_id = d.batter_id
join people pw on pw.person_id = d.bowler_id
left join wickets w using (match_id, innings_no, seq)
left join people po on po.person_id = w.player_out_id
where not i.is_super_over;

-- The read-only role the agent's run_sql uses.
grant usage on schema public to scorer_ro;
grant select on all tables in schema public to scorer_ro;
grant select on match_summary, bat_innings, bowl_innings, dismissals, balls to scorer_ro;
-- The agent must never read other people's questions or feedback.
revoke all on conversations, traces, feedback, ingest_runs from scorer_ro;
