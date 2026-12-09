select
    db as database,
    name,
    field
from {{ ref('raw_databases') }}
