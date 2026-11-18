-- Expected with today's independently generated telemetry tenants; do not
-- attach another tenant's sentiment or remove these rows from fleet SLA.
{{ config(severity='warn') }}

select t.tenant_id, t.interaction_id
from {{ ref('stg_ai_telemetry') }} t
where not exists (
    select 1
    from {{ ref('stg_interaction_events') }} i
    where i.tenant_id = t.tenant_id
        and i.interaction_id = t.interaction_id
)
