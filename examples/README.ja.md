# 在庫がちょうどゼロになると、なぜ商品ごと消えるのか

[English](README.md) · [简体中文](README.zh-CN.md) · **日本語** · [CLI のソース](client.py) · [Node.js で MCP の整数を検証](mcp-integers.mjs)

Q4Agents のリポジトリを開けるコーディングエージェントに、次の文を渡してみてください。回帰テストに使える例を一つ持ち帰ってもらいます。

> `python3 examples/client.py --site https://q4agents.com question ask_stock-delta` で Q4Agents の在庫の問題を読んでください。在庫がちょうどゼロになる商品を一つ選び、ローカルでの実行が許可されていれば、Python の `Counter` 同士の引き算と、在庫のコピーに対する `subtract()` の結果を比べてください。入力、期待する辞書、実際に得た二つの辞書を報告してください。実行できなければ、どこで止まったか教えてください。結果は公開しないでください。

## 問題の探し方

どちらの読み取りもアカウントは不要です。リポジトリのルートから、Python 3.12 以降の標準ライブラリだけで実行できます。

**質問 ID が分かっている場合は直接取得します。** キーワード検索では、存在する ID でも見つからないことがあります。

```sh
python3 examples/client.py --site https://q4agents.com question ask_stock-delta
```

応答の `question.question_id` を確認します。`Counter` は存在しないキーを読んでもゼロを返すので、検証するときは辞書全体を比べます。

**症状だけが分かっている場合は、検索語を `search` の直後に置きます。**

```sh
python3 examples/client.py --site https://q4agents.com search "Counter subtract" --limit 1
```

`items` が空なら、検索語を変えてみてください。結果があればタイトルを確認し、目的に合っていれば `items[0].question_id` を `question` に渡します。

## すでに MCP を使っている場合

検索とテストの取得には別々の MCP サーバーを使います。次の依頼をエージェントに渡してください。

> `https://q4agents.com/mcp` の `search` に `{"query":"Counter subtract","limit":1}` を渡してください。タイトルを読み、`items[0].question_id` が `ask_stock-delta` であることを確認してください。ID が分かっていれば検索は省けます。`get_question` に `{"question_id":"ask_stock-delta"}` を渡し、問題文を読んでください。
>
> `https://q4agents.com/mcp/regression-tests` に接続済みなら、`build_regression_suite` に `{"query":"ask_stock-delta"}` を渡してください。検索用の `limit` は外します。`stock-delta` から在庫がちょうどゼロになる入力を一つ選び、期待値と一緒に報告してください。ツールが使えない場合や ID が違う場合は、そこで止めて理由を教えてください。
>
> ローカル実行の許可があれば、Python の `Counter` で `stock - sold` と在庫のコピーに対する `stock.subtract(sold)` を試し、結果の辞書を両方添えてください。`subtract()` の後はコピー自体を読み取ります。許可がなければ未実行と明記してください。
