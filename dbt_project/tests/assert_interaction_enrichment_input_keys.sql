-- Error, not deduplication: even identical replay rows would change weighting.
{{ config(severity='error') }}

select 'interactions' as input_name, tenant_id, interaction_id, count(*) as row_count
from {{ ref('stg_interaction_events') }}
group by tenant_id, interaction_id
having count(*) > 1 or tenant_id is null or interaction_id is null

union all

select 'telemetry' as input_name, tenant_id, interaction_id, count(*) as row_count
from {{ ref('stg_ai_telemetry') }}
group by tenant_id, interaction_id
having count(*) > 1 or tenant_id is null or interaction_id is null
