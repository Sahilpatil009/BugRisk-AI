-- Run as the trusted API owner after 002, before restarting API and worker.
begin;
create table if not exists pull_request_runs (
  analysis_id varchar(36) primary key references analyses(id) on delete cascade,
  pull_request_id varchar(36) not null references pull_requests(id) on delete cascade,
  delivery_id varchar(100) not null unique,
  event_at timestamptz,
  comment_status varchar(16) not null default 'PENDING'
);
create index if not exists ix_pull_request_runs_pull_request_id
  on pull_request_runs(pull_request_id);
alter table pull_request_runs enable row level security;
drop policy if exists pull_request_runs_owner on pull_request_runs;
create policy pull_request_runs_owner on pull_request_runs for select
using (exists (
  select 1 from pull_requests p
  join repositories r on r.id = p.repository_id
  join analyses a on a.repository_id = r.id
  where p.id = pull_request_runs.pull_request_id
    and a.id = pull_request_runs.analysis_id
    and r.user_id = current_setting('app.current_user_id', true)
));

insert into pull_request_runs (analysis_id, pull_request_id, delivery_id, comment_status)
select analysis_id, id, coalesce(last_delivery_id, 'legacy-' || id),
  case when status = 'COMPLETED' then 'UNKNOWN'
       when status = 'FAILED' then 'SKIPPED' else 'PENDING' end
from pull_requests where analysis_id is not null
on conflict do nothing;
commit;
