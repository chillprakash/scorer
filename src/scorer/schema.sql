-- Scorer schema. Facts as Cricsheet gives them; the stat rules of
-- spec/stats.md live in the views at the bottom, which are what the agent
-- queries. Safe to run again.

create extension if not exists pg_trgm;
create extension if not exists unaccent;

create table if not exists matches (
  match_id        integer primary key,     -- Cricsheet id; negative for prefixed file names
  source_key      text not null unique,     -- the Cricsheet file name without .json
  revision        integer not null,
  data_version    text not null,
  match_type      text not null,            -- T20, IT20, ODI, ODM, Test, MDM
  gender          text not null,            -- male, female
  team_type       text not null,            -- international, club
  event_name      text,                     -- e.g. Indian Premier League
  match_number    integer,
  event_stage     text,                     -- e.g. Final, Qualifier 1
  season          text not null,            -- e.g. 2024, 2026/27
  start_date      date not null,
  end_date        date not null,
  city            text,
  venue           text not null,
  team1           text not null,
  team2           text not null,
  toss_winner     text,
  toss_decision   text,
  winner          text,                     -- null for tie, draw, no result
  result          text,                     -- tie, draw, no result; null when there is a winner
  won_by_runs     integer,
  won_by_wickets  integer,
  won_by_innings  boolean not null default false,
  method          text,                     -- e.g. D/L
  eliminator      text,                     -- super over / bowl-out winner
  player_of_match text[] not null default '{}',
  overs_per_side  integer,
  balls_per_over  integer not null default 6
);
create index if not exists matches_event on matches (event_name, season);
create index if not exists matches_type on matches (match_type, gender, team_type, start_date);

create table if not exists people (
  person_id   text primary key,
  name        text not null,                -- Cricsheet's display name, e.g. V Kohli
  unique_name text not null,
  cricinfo_id text
);
create table if not exists person_names (   -- every name a person appears under
  person_id text not null references people,
  name      text not null,
  primary key (person_id, name)
);
create index if not exists person_names_trgm on person_names using gin (lower(name) gin_trgm_ops);

create table if not exists match_players (
  match_id  integer not null references matches on delete cascade,
  team      text not null,
  person_id text not null,
  name      text not null,
  primary key (match_id, person_id)
);
create index if not exists match_players_person on match_players (person_id);

create table if not exists innings (
  match_id      integer not null references matches on delete cascade,
  innings_no    integer not null,           -- 1-based, in order played
  batting_team  text not null,
  bowling_team  text not null,
  is_super_over boolean not null default false,
  target_runs   integer,
  target_overs  numeric,
  declared      boolean not null default false,
  forfeited     boolean not null default false,
  primary key (match_id, innings_no)
);

create table if not exists deliveries (
  match_id       integer not null,
  innings_no     integer not null,
  seq            integer not null,          -- order within the innings, 1-based
  over_no        integer not null,          -- 0-based, as Cricsheet
  ball_label     text,                      -- Cricsheet actual_delivery, e.g. 12.3
  batter_id      text not null,
  bowler_id      text not null,
  non_striker_id text not null,
  runs_batter    integer not null,
  runs_extras    integer not null,
  runs_total     integer not null,
  non_boundary   boolean not null default false,
  wides          integer not null default 0,
  noballs        integer not null default 0,
  byes           integer not null default 0,
  legbyes        integer not null default 0,
  penalty        integer not null default 0,
  primary key (match_id, innings_no, seq),
  foreign key (match_id, innings_no) references innings on delete cascade
);
create index if not exists deliveries_batter on deliveries (batter_id);
create index if not exists deliveries_bowler on deliveries (bowler_id);

create table if not exists wickets (
  match_id      integer not null,
  innings_no    integer not null,
  seq           integer not null,
  player_out_id text not null,
  kind          text not null,
  bowler_credit boolean not null,           -- counts as the bowler's wicket
  fielder_ids   text[] not null default '{}',
  foreign key (match_id, innings_no, seq) references deliveries on delete cascade
);
create index if not exists wickets_out on wickets (player_out_id);

create table if not exists ingest_runs (
  id         bigserial primary key,
  started_at timestamptz not null default now(),
  finished_at timestamptz,
  files      integer,
  inserted   integer,
  updated    integer,
  unchanged  integer,
  failed     integer,
  ms         integer
);

-- What the app records: conversations, one trace per answer, and feedback.
create table if not exists conversations (
  id         text primary key,
  created_at timestamptz not null default now()
);
create table if not exists traces (
  id              text primary key,
  conversation_id text not null references conversations on delete cascade,
  created_at      timestamptz not null default now(),
  question        text not null,
  model           text not null,
  kind            text not null,
  text            text not null,
  grounded        boolean not null,
  retries         integer not null default 0,
  stop            text,
  steps           jsonb not null,
  input_tokens    integer not null,
  output_tokens   integer not null,
  llm_calls       integer not null,
  inr             numeric(12, 5) not null,
  ms              integer not null
);
create index if not exists traces_conversation on traces (conversation_id, created_at);
create index if not exists traces_created on traces (created_at);
create table if not exists feedback (
  trace_id   text not null references traces on delete cascade,
  rating     text not null check (rating in ('up', 'down')),
  note       text,
  created_at timestamptz not null default now()
);
