-- Search index for resolve_entity: every name a player, team, venue or
-- competition goes by, with enough context ("IPL 2008-2026, 252 matches")
-- for the model or the user to tell two Sharmas apart. Rebuilt after ingest.

drop materialized view if exists entity_index cascade;

create materialized view entity_index as
with pm as (
  select mp.person_id, count(*) as matches, min(m.start_date) as first, max(m.start_date) as last,
         mode() within group (order by mp.team) as main_team,
         mode() within group (order by coalesce(m.event_name, m.match_type)) as main_event,
         bool_or(m.gender = 'female') as female
  from match_players mp join matches m using (match_id)
  group by mp.person_id
), player_names as (
  select person_id, name from person_names
  union select person_id, name from people
), best as (
  select distinct on (person_id) person_id, name as display
  from player_names where name ~ '^[A-Z][a-z]+ ' order by person_id, length(name) desc
)
select 'player'::text as kind, n.person_id as id, coalesce(b.display, p.name) as display, n.name as alias,
       pm.matches, pm.first, pm.last,
       pm.main_team || ', ' || pm.main_event || ', ' || extract(year from pm.first) || '-' || extract(year from pm.last)
         || ', ' || pm.matches || ' matches' || case when pm.female then ' (women)' else '' end as detail
from player_names n join people p using (person_id) join pm using (person_id) left join best b using (person_id)
union all
select 'team', t.team, t.team, t.team, count(*), min(t.start_date), max(t.start_date),
       string_agg(distinct t.gender || ' ' || t.team_type, ', ') || ', ' || count(*) || ' matches'
from (select team1 as team, start_date, gender, team_type from matches union all
      select team2, start_date, gender, team_type from matches) t group by t.team
union all
select 'venue', venue, venue, venue, count(*), min(start_date), max(start_date),
       coalesce(max(city), '') || ', ' || count(*) || ' matches'
from matches group by venue
union all
select 'competition', event_name, event_name, event_name, count(*), min(start_date), max(start_date),
       string_agg(distinct match_type || ' ' || gender, ', ') || ', ' || extract(year from min(start_date)) || '-'
         || extract(year from max(start_date)) || ', ' || count(*) || ' matches'
from matches where event_name is not null group by event_name;

create index on entity_index using gin (lower(alias) gin_trgm_ops);
create index on entity_index (kind, lower(alias));
grant select on entity_index to scorer_ro;
