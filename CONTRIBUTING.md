# ビルドと更新

データセットの概要は [README.md](README.md) にあります。ここにはこのリポジトリでデータセットをビルド・更新する手順を書きます。

## ビルド

```bash
git clone https://github.com/queria-io/dataset-shared.git shared  # 更新は git -C shared pull
uv sync
scripts/build.sh   # fdl checkout → python main.py → fdl commit
```

系列の一覧は毎回全 DB 分を取得し（DB ごとに 1 リクエスト）、値は公開中のバージョンと比べて最終更新日が変わった系列だけを取得します。変わっていない系列の値は公開中のバージョンから写します。公開中のバージョンに値が 1 行も無い系列は取り直します。公開中のバージョンが無いとき（初回、`FDL_WORKING` の無い手元のビルド、Build ワークフロー）は全系列の値を取得します。全系列の取得はおよそ 1,800 リクエストで 2〜3 時間かかります。API に負荷をかけないよう、リクエストは 1 件ずつ、間を 1 秒以上空けて送ります。

Apply は毎日 2 時 37 分（日本時間）に動くよう設定しています。GitHub の定期実行は混雑すると遅れて始まります。
