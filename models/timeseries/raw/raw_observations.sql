{# 値。pipelines/boj.py が DB ごとに、取り直した系列を data/<db>/observations.csv.gz に、
   公開中のバージョンから写した系列を data/<db>/observations_previous.csv.gz に、
   それより前のバージョンから写した系列を data/<db>/observations_earlier*.csv.gz に書く。取得したままの形。
   これらを 1 つの read_csv で読むと後のファイルの行が落ちることがあったので、別々に読んで足す。
   区切りと引用符は自動で判定させない。並びの先頭のファイルが見出しだけ (その DB の系列を全部取り直した日) だと、
   判定を誤って全ファイルの行が 0 行になる #}

{% set files = ['observations', 'observations_previous', 'observations_earlier*'] %}
{% for name in files %}
select *
from read_csv(
    'data/*/{{ name }}.csv.gz',
    header = true,
    filename = true,
    auto_detect = false,
    delim = ',',
    quote = '"',
    escape = '"',
    columns = {'series_code': 'VARCHAR', 'period': 'VARCHAR', 'value': 'VARCHAR'}
)
{% if not loop.last %}union all{% endif %}
{% endfor %}
