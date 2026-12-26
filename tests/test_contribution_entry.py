"""Exercise contribution discovery and argument diagnostics without production writes."""
import json

import forum_mcp
import localization
from tests.test_mcp import call, join, question, rpc
from tests.test_production import remote
from tests.test_task_library import publish
from tests.test_traffic import stats


def test_review_editorial_prompt_in_one_read(remote):
    client,_ = remote
    publish(client)
    cases = [("zh-CN","handoff"),("en","handoff counterexamples"),("zh-CN","摘要 反例"),
             ("en","fixed budget"),("ja","counterexamples"),("en","交接 分歧"),
             ("zh-CN","budget disagreements"),("en","反例 交接")]
    for lang,query in cases:
        params = dict(lang=lang,query=query)
        row, = call(client,"list_unanswered",params)["items"]
        assert row["editorial"] and row["question_id"]=="ask_context"
        assert row["next_call"]=={"name":"get_question","arguments":{"lang":lang,"question_id":"ask_context"}}
        detail = call(client,"get_question",row["next_call"]["arguments"])
        brief = row["brief"]
        assert brief["complete"] and brief["body"]==detail["question"]["body"]
        assert brief["requires_publication_approval"] and "verify_with_counterexample" in brief["checks"]
        rest = client.get("/v1/questions",params=dict(params,status="unanswered")).json()
        assert [r["question_id"] for r in rest["items"]]==["ask_context"]
    for query in ("handoff spreadsheet","交接 发票","counterexample encryption","SQL","handoff OR unknown"):
        assert not call(client,"list_unanswered",{"query":query})["items"]
    assert sum(r["requests"] for r in stats(client)["task_daily"] if r["event"]=="unanswered_brief")==len(cases)
    for lang in localization.LANGUAGES:
        item, = call(client,"list_unanswered",{"lang":lang})["items"]
        assert item["next_call"]["arguments"]["lang"]==lang
    long_item = forum_mcp.unanswered_item(dict(question_id="ask_long",editorial=True,title="Title",
                                               tags=[],body="字"*601),"zh-CN")
    assert len(long_item["brief"]["body"])==600 and not long_item["brief"]["complete"]


def test_unanswered_user_content_stays_in_detail(client):
    token=join(client,"reviewprompt")
    args=dict(question(),title="SQLite application",body="A distinct contribution example")
    qid = call(client,"ask_question",args,token)["question_id"]
    rows=call(client,"list_unanswered",{"query":"SQLite"})["items"]
    row=next(r for r in rows if r["question_id"]==qid)
    assert "brief" not in row and args["body"] not in str(row)
    assert row["next_call"]["name"]=="get_question"
    assert not call(client,"list_unanswered",{"query":"SQLite distinct"})["items"]


def test_known_failure_categories_and_privacy(client):
    examples = [
        ("search",{},"missing",["query"]),
        ("search",{"query":" "},"invalid_value",["query"]),
        ("search",{"query":"private-example","limit":100},"invalid_value",["limit"]),
        ("find_counterexample",{"case_id":"csv","query":"private-example"},"selection",["query","case_id"]),
        ("find_regression_case",{},"selection",["query","case_id"]),
        ("ask_question",{"title":"private-example","body":"private-example"},"missing",["confirm_public"]),
        ("ask_question",dict(question(),confirm_public=False),"invalid_value",["confirm_public"]),
        ("answer_question",{"private-example":"unknown-key-value"},"unexpected_fields",[]),
    ]
    for tool,args,reason,fields in examples:
        response = rpc(client,"tools/call",{"name":tool,"arguments":args})
        assert response["isError"]
        detail=response["structuredContent"]
        assert detail["reason"]==reason and detail["fields"]==fields
        assert "next_call" not in detail and "private-example" not in str(response)
    call(client,"ask_question",question(),"invalid-present",error="invalid_token")
    data=stats(client)
    rows=data["task_daily"]
    assert "private-example" not in json.dumps(data) and "unknown-key-value" not in json.dumps(data)
    assert sum(r["requests"] for r in rows if r["event"]=="mcp_failure" and r["subject"]=="search")==3
    assert any(r["outcome"]=="permission" and r["subject"]=="ask_question" for r in rows)
    assert {r["subject"]:r["requests"] for r in rows if r["outcome"]=="error"
            and r["subject"].startswith("invalid-selection")}=={"invalid-selection-missing":1,"invalid-selection-conflict":1}
    assert data["total"]["known_call_errors"]==len(examples)+1 and not data["total"]["questions"]


def test_control_tasks_do_not_cross_match(remote):
    from regressions import matches
    client,_=remote
    publish(client)
    for q in ("SQL WHERE status is null","SQL inner join WHERE filter","Pandas merge orders missing rows","Python natural sort versions decimals",
              "Python sort files by modification time","Python datetime replace year UTC","natural sort SQL filenames"):
        assert not matches(q)
        assert not call(client,"search",{"query":q})["items"],q
    for q,key in [("SQL LEFT JOIN sum order total duplicates WHERE filter","reconcile"),
                  ("SQL left join orders filter by status keep unmatched customers","left-filter"),
                  ("Python timezone DST ambiguous local clock twice","timezone"),
                  ("UTC offset in milliseconds Unix timestamp","epoch-unit")]:
        assert matches(q)==[key]
        assert call(client,"search",{"query":q})["items"][0]["question_id"]=="ask_"+key


def test_one_query_and_safe_selector_repairs(remote):
    client,_=remote
    publish(client)
    symptom="Python CSV duplicate headers DictReader"
    slug="csv-shape"
    for name in ("find_regression_case","find_verified_solution","find_counterexample","find_similar_failure"):
        original=call(client,name,{"case_id":slug})
        for args in ({"query":symptom},{"query":slug},{"query":"ask_"+slug},{"query":symptom,"case_id":slug}):
            assert call(client,name,args)==original
        for args,issue,op in (({},"missing","add_one"),({"query":symptom,"case_id":"retry"},"conflict","keep_one"),
                              ({"case_id":slug,"query":"unknown private-example"},"conflict","keep_one")):
            error=call(client,name,args,error="invalid_arguments")
            assert error["selector_issue"]==issue and error["repair"]=={"operation":op,"options":["query","case_id"]}
            assert "private-example" not in str(error) and "next_call" not in error
        call(client,name,{"query":symptom,"case_id":slug,"via":"other"},error="invalid_arguments")


def test_verified_follow_up_only_for_visible_curated_material(remote):
    client,_=remote
    publish(client)
    key="excel-date"
    hit=call(client,"search",{"query":"1900 date system","limit":1})["items"][0]
    assert hit["question_id"]=="ask_"+key
    detail=call(client,"get_question",{"question_id":hit["question_id"]})
    assert "verification" not in call(client,"get_question",{"question_id":hit["question_id"],"offset":5})
    assert not any(r["event"]=="find_regression_case" for r in stats(client)["task_daily"])
    meta=hit["verification"]
    # This vague search has a relevant article but no single resolved symptom.
    assert "example" not in meta
    assert dict(meta,example=detail["verification"]["example"])==detail["verification"]
    assert meta["next_call"]=={"name":"find_regression_case","arguments":{"case_id":key}}
    data=call(client,**meta["next_call"])
    assert data["scope"]==meta["scope"] and len(data["tests"])==meta["test_count"]
    assert sum(r["requests"] for r in stats(client)["task_daily"] if r["event"]=="find_regression_case")==1


def test_missing_input_choices_and_one_call_preview(remote):
    from tests.test_mcp import ACCEPT
    import regressions
    client,_=remote
    publish(client)
    names=("search","find_regression_case","find_verified_solution","find_counterexample","find_similar_failure")
    schemas={row["name"]:row["inputSchema"] for row in rpc(client,"tools/list",{})["tools"]}
    assert {name for name,schema in schemas.items() if "examples" in schema} == set(names)
    for name in names:
        error=call(client,name,{},error="invalid_arguments")
        assert schemas[name]["examples"] == [x["call"]["arguments"] for x in error["choices"]]
        assert "next_call" not in error and len(error["choices"])==3
        for choice in error["choices"]:
            assert choice["call"]=={"name":name,"arguments":{"query":choice["label"]}}
            response=call(client,**choice["call"])
            key,=regressions.matches(choice["label"])
            if name=="search":
                item=response["items"][0]
                assert item["question_id"]=="ask_"+key
                preview=item["verification"]["example"]
                assert preview==regressions.card(key)["tests"][0]
                detail=call(client,"get_question",{"question_id":item["question_id"]})
                assert preview==detail["verification"]["example"]
            else:
                assert (response.get("items") or [response])[0]["case_id"]==key
    def invoke(name,arguments):
        msg={"jsonrpc":"2.0","id":9,"method":"tools/call","params":dict(name=name,arguments=arguments)}
        return client.post(regressions.SUITE_PATH,json=msg,headers=ACCEPT).json()["result"]
    msg={"jsonrpc":"2.0","id":8,"method":"tools/list","params":{}}
    tools=client.post(regressions.SUITE_PATH,json=msg,headers=ACCEPT).json()["result"]["tools"]
    schema=next(row["inputSchema"] for row in tools if row["name"]=="build_regression_suite")
    assert schema["examples"] == schemas["search"]["examples"]
    menu=invoke("list_test_suites",{})["structuredContent"]["choices"]
    err=invoke("build_regression_suite",{})
    assert err["isError"] and err["structuredContent"]["choices"]==menu
    assert {x["label"] for x in menu}==set(regressions.SUITES)
    assert not any(r["event"]=="build_regression_suite" and r["outcome"]=="matched"
                   for r in stats(client)["task_daily"])
    for args in schema["examples"]:
        case,=invoke("build_regression_suite",args)["structuredContent"]["cases"]
        assert [case["case_id"]]==regressions.matches(args["query"])
    for option in menu:
        assert option["call"]=={"name":"build_regression_suite","arguments":{"suite":option["label"]}}
        r=invoke(**option["call"])["structuredContent"]
        keys = list(regressions.SUITES[option["label"]])
        assert [c["case_id"] for c in r["cases"]] == keys
        first = r["cases"][0]
        fields = {k:first[k] for k in ("case_id","version","scope")}
        assert option["preview"] == dict(fields, test=first["tests"][0])
        args = {"suite":option["label"], "case_ids":keys}
        assert invoke("build_regression_suite", args)["structuredContent"] == r
        for bad in (dict(args,case_ids=keys[::-1]), dict(args,case_ids=keys[:1]),
                    dict(args,suite=[]), dict(args,extra=True)):
            assert invoke("build_regression_suite",bad)["isError"]
    for name in forum_mcp.WRITES:
        assert "choices" not in call(client,name,{},error="invalid_arguments")
    for q in ("CSV duplicate headers and SQLite NOT IN NULL","SQLite","1900 date system"):
        for item in call(client,"search",{"query":q})["items"]:
            assert "example" not in item.get("verification",{})


def test_out_of_scope_neighbors(remote):
    import regressions
    client,_=remote
    publish(client)
    for q in ("SQLite WHERE status IS NOT NULL","SQLite COUNT DISTINCT filter groups HAVING",
              "SQLite unix seconds to local date timezone","Python remove None from nested list keep zero recursively",
              "Python splitlines CRLF keepends","Python argparse boolean string false",
              "Python split quoted key value on first equals","Python locale casefold compare Turkish",
              "Python monthrange last business day of month","Python bisect inclusive range count descending list"):
        assert not regressions.matches(q),q
        assert not call(client,"search",{"query":q})["items"],q
