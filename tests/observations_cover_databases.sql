-- 系列のある DB には、値のある系列が 1 つ以上ある。値がまとめて欠けたバージョンを公開しない
select s.database
from {{ ref('series') }} as s
left join {{ ref('observations') }} as o using (database, series_code)
group by s.database
having count(o.series_code) = 0
