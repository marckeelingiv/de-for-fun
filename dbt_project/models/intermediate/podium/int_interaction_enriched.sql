{{ config(materialized='view') }}

-- One row per (tenant_id, interaction_id) for valid, unique source keys.
-- Duplicate inputs are rejected by assert_interaction_enrichment_input_keys;
-- never choose a telemetry winner or aggregate conflicting sentiment here.
select
    i.tenant_id,
    i.merchant_id,
    i.interaction_id,
    i.timestamp,
    i.is_inbound,
    i.is_sms,
    t.sentiment_score
from {{ ref('stg_interaction_events') }} i
left join {{ ref('stg_ai_telemetry') }} t
    on i.tenant_id = t.tenant_id
    and i.interaction_id = t.interaction_id
