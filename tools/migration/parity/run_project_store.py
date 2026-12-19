"""M06/M07: one representative end-to-end account/book/source editing workflow."""
from __future__ import annotations
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
ROOT=Path(__file__).resolve().parents[3]
def normalize(value):
    # Timestamps may differ by seconds across independent processes. Preserve
    # empty/nonempty state and all other data.
    if isinstance(value,dict):
        return {k: ("<timestamp>" if v else v) if k in {"created_at","updated_at","edited_at","translated_at","translation_edited_at","normalized_at","published_at","fetched_at","rescued_at","rulate_bookmark_checked_at","rulate_metadata_checked_at","last_level_sync_at","discovered_at","confirmed_at"} else json.loads(v) if k=="plan_json" and isinstance(v,str) else normalize(v) for k,v in value.items()}
    if isinstance(value,list):return [normalize(v) for v in value]
    return value
def publication_fixture(store,v):
    from full_cycle_app.publishing.content import prepare_chapter_for_publish
    import re
    source,index,remote=v["source"],v["index"],v["remote"]
    row=store.get_source_chapter(source,index)
    item=prepare_chapter_for_publish(row)
    assert store.mark_publish_pending(project_source_id=source,chapter_indexes=[index])==1
    if remote>0:
        store.mark_chapter_remote_created(project_source_id=source,chapter_index=index,rulate_chapter_id=remote)
    if v["terminal"]=="published":
        match=re.search(r"(?:глава|chapter)\s*№?\s*(\d+)",item["title"],flags=re.IGNORECASE)
        store.record_published_rulate_chapter(project_id=v["project"],project_source_id=source,
            chapter_index=index,rulate_chapter_id=remote,chapter_number=int(match.group(1)) if match else None,
            chapter_title=item["title"],chapter_html=item["html"],is_paid=v["paid"],is_delayed=v["delayed"])
    elif v["terminal"]=="failed":
        store.mark_chapter_publish_failed(project_source_id=source,chapter_index=index,error="fixture save failure")
    else:
        store.finish_publish_pending(project_source_id=source,chapter_indexes=[index],stopped=True)
    return store.get_source_chapter(source,index)

def reupload_fixture(store,v):
    from full_cycle_app.publishing.content import prepare_chapter_for_publish
    payload=store.get_rulate_chapter_maintenance_payload(v["project"],v["remote"])
    assert payload
    if v["file"]:
        title,body=v["title"],v["html"]
    else:
        prepared=[prepare_chapter_for_publish(p) for p in payload["translated_parts"]]
        assert prepared
        title=prepared[0]["title"]
        body="\n\n".join(p["html"].strip() for p in prepared if p["html"].strip())
    store.mark_rulate_chapter_reuploaded(v["project"],v["remote"],chapter_title=title,
        chapter_html=body,mark_source_published=not v["file"])
    return dict(title=title,html=body)

def sync_fixture(store,v):
    pid=v["project"]
    if v["op"]=="sync_toc":
        snapshot=v["snapshot"]
        store.replace_rulate_chapter_snapshot(pid,snapshot["chapters"],
            cover_url=snapshot["cover_url"],genres=snapshot["genres"],tags=snapshot["tags"],
            site_status=snapshot["site_status"],lifecycle_status=snapshot["lifecycle_status"],
            bookmark_count=snapshot["bookmark_count"])
    elif v["success"]:
        store.apply_rulate_text_sync_batch(pid,successes=[(v["remote"],v["html"])])
    else:
        store.apply_rulate_text_sync_batch(pid,failures=[(v["remote"],v["error"])])
    return store.rulate_sync_counts(pid)

def ad_fixture(store,v):
    from full_cycle_app.advertising.block import build_ad_block
    from full_cycle_app.advertising.bulk import prepare_bulk_chapter_ads
    op=v["op"];aid=v["account"];pid=v.get("project")
    if op=="ad_settings":
        return store.save_account_ad_settings(aid,pool_mode=v.get("mode"),
            min_book_id=v.get("minimum"),project_changes=v.get("changes"))
    if op=="ad_pool":return store.list_ad_projects(account_id=aid,exclude_project_id=pid)
    if op=="ad_counts":
        summary=store.get_project_ad_summary(pid)
        return {key:summary[key] for key in ("usage_count","mapped_chapters","pending_regen")}
    if op=="ad_write":
        chapter=next(row for row in store.list_project_ad_chapter_targets(pid,mode="all")
            if row["rulate_chapter_id"]==v["remote"])
        url=chapter["chapter_url"]
        html,chosen=build_ad_block(store.list_ad_projects(account_id=aid,exclude_project_id=pid),seed_text=url)
        return store.upsert_chapter_ad(owner_project_id=pid,rulate_chapter_id=v["remote"],
            chapter_url=url,ad_html=html,chosen_projects=chosen,last_action="create")
    if op=="ad_bulk":
        plan=prepare_bulk_chapter_ads(store,account_id=aid,owner_project_ids=v["owners"],
            advertised_project_ids=v["advertised"],position=v["position"])
        return [dict(owner=t["owner_project_id"],chapter=t["rulate_chapter_id"],html=t["ad_html"],
            chosen=t["chosen_projects"]) for t in plan["tasks"]]
    raise ValueError(op)

def boosty_fixture(store,v):
    from datetime import datetime
    from dataclasses import asdict
    from full_cycle_app.boosty.builder import build_post_plan
    from full_cycle_app.boosty.service import BoostyPlanningService
    op=v["op"]
    if op=="boosty_get_settings":return store.get_boosty_project_settings(v["project"])
    if op=="boosty_assign":return store.assign_boosty_book_account(v["project"],v["account"])
    if op=="boosty_require":return store.require_boosty_book_account(v["project"],v["account"])
    if op=="boosty_eligible":return store.list_boosty_unassigned_books(v["account"])
    if op=="boosty_save_settings":
        return store.save_boosty_project_settings(project_id=v["project"],account_id=v["account"],start_chapter_index=v["start"],
            first_part_number=v["part"],char_limit=v["limit"],access_mode=v["access"],subscription_level_id=v.get("level"),
            first_publish_at=datetime.fromisoformat(v["date"]),interval_days=v["interval"],enabled=v["enabled"])
    if op=="boosty_account":return store.ensure_boosty_account(creator_slug=v["slug"],profile_dir=v["profile"])
    if op=="boosty_auth":return store.set_boosty_account_auth_status(v["account"],v["status"])
    if op=="boosty_levels":return store.replace_boosty_subscription_levels(account_id=v["account"],levels=v["levels"])
    if op=="boosty_plan":
        settings=dict(v["settings"]);settings["first_publish_at"]=datetime.fromisoformat(settings["first_publish_at"])
        posts=build_post_plan(chapter_rows=v["rows"],**settings)
        return store.merge_boosty_post_plan(project_id=settings["project_id"],posts=posts)
    if op=="boosty_preview":
        settings=dict(v["settings"]);settings["first_publish_at"]=datetime.fromisoformat(settings["first_publish_at"])
        settings.pop("project_source_id");settings.pop("book_title")
        posts=BoostyPlanningService(store).preview_project(start_chapter_index=v["start"],end_chapter_index=v.get("end"),**settings)
        result=[asdict(p) for p in posts]
        for p in result:p["scheduled_at"]=p["scheduled_at"].isoformat(timespec="minutes")
        return json.loads(json.dumps(result,ensure_ascii=False))
    if op=="boosty_upload":
        pid=v["post"];row=store.get_boosty_post(pid)
        if not row or row["account_id"]!=v["account"] or row["status"]!="ready" or row["remote_url"]:
            raise ValueError("fixture admission")
        store.set_boosty_post_status(pid,status="uploading")
        outcome=v["outcome"]
        if outcome=="uncertain":store.set_boosty_post_status(pid,status="uncertain",last_error="fixture review")
        elif outcome=="cancelled":store.set_boosty_post_status(pid,status="ready")
        elif outcome=="failed":store.set_boosty_post_status(pid,status="failed",last_error="fixture form error",increment_retry=True)
        elif outcome=="scheduled":store.set_boosty_post_status(pid,status="scheduled",remote_url=v["url"],confirmation_method="browser")
        return store.get_boosty_post(pid)
    if op=="boosty_recover":return store.recover_interrupted_boosty_posts()
    if op=="boosty_retry":return store.retry_boosty_post_after_review(v["post"])
    if op=="boosty_posts":return store.list_boosty_posts(project_id=v["project"])
    if op=="boosty_link":return store.link_boosty_planned_post(v["post"],remote_url=v["url"],creator_slug=v["slug"],manually_confirmed=v["confirmed"],publication_state=v["state"])
    if op=="boosty_reschedule":return store.reschedule_boosty_unpublished_post(v["post"],v["when"])
    if op=="boosty_delete":return store.delete_boosty_ready_post(v["post"])
    if op=="boosty_external":return store.record_boosty_external_post(project_id=v["project"],creator_slug=v["slug"],remote_url=v["url"],title=v["title"],part_number=v["part"],first_chapter_index=v["first"],last_chapter_index=v["last"],confirmation_status="confirmed" if v["confirmed"] else "linked",publication_state=v["state"],scheduled_at=v.get("when",""))
    if op=="boosty_external_confirm":return store.confirm_boosty_external_post(v["external"])
    if op=="boosty_txt":
        from full_cycle_app.boosty.txt_export import export_boosty_parts_txt
        with tempfile.TemporaryDirectory(prefix="fuul-boosty-txt-") as directory:
            result=export_boosty_parts_txt(v["rows"],directory,book_title=v["book_title"],rulate_book_id=123,creator_slug="fixture-creator",project_id=6,account_id=2)
            return dict(part_count=result.part_count,char_count=result.char_count,files={p.name:p.read_bytes().decode("utf-8") for p in result.directory.iterdir()})
    if op=="boosty_summary":return store.list_boosty_book_summaries(v.get("owner"))
    if op=="boosty_overview":return sorted(store.list_boosty_book_overviews(),key=lambda row:row["project_id"])
    if op=="boosty_detail":return store.get_boosty_book_detail(v["project"])
    if op=="boosty_compact":
        from full_cycle_app.boosty.manager import compact_chapter_ranges
        return compact_chapter_ranges(v["values"])
    if op=="boosty_run":
        from full_cycle_app.boosty.manager import next_unplanned_chapter_run
        return list(next_unplanned_chapter_run({"not_planned":v["values"]}))
    if op=="boosty_headers":return store.list_boosty_post_headers(v["project"],account_id=v.get("account"))
    if op=="boosty_external_list":return store.list_boosty_external_posts(v["project"],account_id=v.get("account"))
    raise ValueError(op)

def run_python(store,v):
    op=v["op"]
    if op=="import_ready":return store.import_prepared_chapter_translations(project_source_id=v["source"],translations=v["items"])
    if op=="publication_fixture":return publication_fixture(store,v)
    if op=="reupload_fixture":return reupload_fixture(store,v)
    if op in {"sync_toc","sync_text"}:return sync_fixture(store,v)
    if op.startswith("ad_"):return ad_fixture(store,v)
    if op.startswith("boosty_"):return boosty_fixture(store,v)
    if op=="accounts":return store.list_accounts()
    if op=="add_account":return store.add_account(login=v["login"],site_user_id=v["site_id"],account_url=v["url"],user_agent=v["agent"])
    if op=="projects":return store.list_project_ids(v.get("account"))
    if op=="desktop_projects":
        return [{k:value for k,value in row.items() if k not in {"translator_hover_members","translator_team_member_count"}} for row in store.list_projects(v["account"])]
    if op=="project":return store.get_project(v["project"])
    if op=="add_project":return store.add_project(rulate_book_id=v["book"],rulate_url=v["url"],title_ru=v["title"],account_id=v["account"],rulate_chapter_count=v["count"])
    if op=="pin":return store.set_project_pinned(v["project"],v["value"])
    if op=="lifecycle":return store.set_project_lifecycle_status(v["project"],v["value"])
    if op=="prompt":return store.get_project_translation_prompt(v["project"])
    if op=="save_prompt":return store.save_project_translation_prompt(v["project"],name=v["name"],text=v["text"])
    if op=="sources":return store.list_sources(v["project"])
    if op=="chapters":return store.list_source_chapters(v["source"])
    if op=="chapter":return store.get_source_chapter(v["source"],v["index"])
    if op=="edit_source":return store.save_source_chapter_edit(project_source_id=v["source"],chapter_index=v["index"],edited_text=v["text"])
    if op=="auto_check":return store.set_source_auto_check(v["source"],v["value"])
    if op=="glossary":return store.list_project_glossary(v["project"])
    if op=="replace_glossary":return store.replace_project_glossary(v["project"],v["items"])
    if op=="save_source":return store.save_source_chapters(project_source_id=v["source"],chapters=v["items"])
    if op=="range":return store.list_source_chapters_range(v["source"],start_chapter_index=v["start"],end_chapter_index=v.get("end"),require_saved=v["saved"])
    if op=="by_indexes":return store.list_source_chapters_by_indexes(v["source"],v["indexes"],require_saved=v["saved"])
    if op=="save_translations":return store.save_chapter_translations(project_source_id=v["source"],translations=v["items"])
    if op=="edit_translation":return store.save_chapter_translation_edit(project_source_id=v["source"],chapter_index=v["index"],translated_html=v["html"],translated_text=v["text"])
    if op=="cleanup_translation":return store.save_chapter_translation_cleanup(project_source_id=v["source"],chapter_index=v["index"],translated_html=v["html"],translated_text=v["text"])
    if op=="clear_translation":return store.clear_chapter_translation(project_source_id=v["source"],chapter_index=v["index"])
    if op=="translated_texts":return store.list_translated_chapter_texts(v["source"])
    if op=="mark_failed":return store.mark_translation_failed(project_source_id=v["source"],chapter_indexes=v["indexes"],error=v["error"])
    if op=="retryable":return store.list_retryable_failed_translation_indexes(v["source"],v["indexes"])
    if op in {"normalize_url","url_identity"}:
        from full_cycle_app.sources.urls import normalize_source_url,source_url_identity
        return (normalize_source_url if op=="normalize_url" else source_url_identity)(v["url"])
    if op=="bind_source":return store.add_or_update_source(project_id=v["project"],source_book_id=v["book"],source_url=v["url"],domain=v["domain"],external_book_id=v["external_id"],toc_count=v["toc"])
    if op=="get_source":return store.get_project_source(v["source"])
    if op=="due_sources":return store.list_due_source_checks(now_utc=v["now"],limit=v["limit"])
    if op=="check_success":return store.mark_source_check_success(project_source_id=v["source"],source_book_id=v["book"],toc_count=v["toc"],toc_hash=v["hash"],new_chapters=v["new"],checked_at=v["checked"],next_check_at=v["next"])
    if op=="check_failure":return store.mark_source_check_failure(project_source_id=v["source"],error=v["error"],checked_at=v["checked"],next_check_at=v["next"],consecutive_errors=v["count"])
    if op=="import_snapshots":return store.import_source_chapter_snapshots(project_source_id=v["source"],chapters=v["items"])
    if op=="auto_state":return store.get_automation_project_state(v["project"])
    if op=="auto_cursor":return store.set_automation_cursor(v["project"],v["index"],rulate_chapter_id=v["rulate"])
    if op=="auto_create":return store.create_automation_run(v["plan"])
    if op=="auto_run":return store.get_automation_run(v["run"])
    if op=="auto_active":return store.get_active_automation_run()
    if op=="auto_runs":return store.list_automation_runs(limit=v["limit"])
    if op=="auto_status":return store.get_automation_run_status(v["run"])
    if op=="auto_update":return store.update_automation_run(v["run"],**v["patch"])
    if op=="auto_finish":return store.finish_automation_run(v["run"],cancelled=v["cancelled"])
    if op=="auto_event":return store.append_automation_event(v["run"],project_id=v["project"],stage=v["stage"],chapter_index=v["index"],level=v["level"],message=v["message"])
    if op=="auto_events":
        return store.list_automation_events_after(v["run"],v["after"],limit=v["limit"]) if "after" in v else store.list_automation_events(v["run"],limit=v["limit"])
    raise AssertionError(op)
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args();args.out.mkdir(parents=True,exist_ok=True)
    sys.path.insert(0,str(ROOT/"src"))
    with tempfile.TemporaryDirectory(prefix="fuul-project-") as directory:
        root=Path(directory);home=root/"home";home.mkdir()
        os.environ.update(HOME=str(home),USERPROFILE=str(home),LOCALAPPDATA=str(home/"local"),APPDATA=str(home/"roaming"),FULL_CYCLE_DATA_DIR=str(root/"isolated"/"data"))
        from full_cycle_app.storage.store import ProjectStore
        py=root/"python"/"projects.sqlite3";rs=root/"rust"/"projects.sqlite3"
        py.parent.mkdir();rs.parent.mkdir();(rs.parent/".fuul-test-profile").write_bytes(b"disposable\n")
        store=ProjectStore(py)
        account=store.add_account(login="owner",site_user_id=1001)
        project=store.add_project(rulate_book_id=1,rulate_url="https://tl.rulate.ru/book/1",title_ru="Первая книга",account_id=account)
        source=store.add_or_update_source(project_id=project,source_book_id=10,source_url="https://example.test/book/10",domain="example.test",external_book_id="10",toc_count=2)
        store.save_source_chapters(project_source_id=source,chapters=[
            {"chapter_index":i,"chapter_title":f"第{i}章","chapter_url":f"https://example.test/{i}","source_text":f"原文 {i}","parse_status":"saved"} for i in (2,1)])
        store.save_chapter_translations(project_source_id=source,translations=[{"chapter_index":1,"translated_html":"<p>Перевод</p>","translated_text":"Перевод"}])
        store.close()
        with closing(sqlite3.connect(py)) as a,closing(sqlite3.connect(rs)) as b:a.backup(b)
        commands=[
            {"op":"accounts"},
            {"op":"add_account","login":" second ","site_id":1002,"url":" https://example.test/owner ","agent":" agent "},
            {"op":"add_account","login":"second","site_id":1002,"url":"","agent":"changed"},
            {"op":"add_project","book":2,"url":" https://example.test/book2 ","title":" Вторая книга ","account":2,"count":-5},
            {"op":"accounts"},{"op":"projects"},{"op":"projects","account":account},{"op":"project","project":2},
            {"op":"pin","project":project,"value":True},{"op":"pin","project":project,"value":True},
            {"op":"lifecycle","project":project,"value":" COMPLETED "},{"op":"project","project":project},
            {"op":"prompt","project":project},{"op":"save_prompt","project":project,"name":" ","text":" Правила перевода "},
            {"op":"prompt","project":project},{"op":"prompt","project":2},
            {"op":"sources","project":project},{"op":"chapters","source":source},
            {"op":"edit_source","source":source,"index":1,"text":" 修订 🐼\n"},
            {"op":"chapter","source":source,"index":1},
            {"op":"edit_source","source":source,"index":2,"text":"Вторая правка"},
            {"op":"chapters","source":source},
            {"op":"auto_check","source":source,"value":False},{"op":"auto_check","source":source,"value":True},
            {"op":"sources","project":project},
            {"op":"replace_glossary","project":project,"items":[{"original":" 蝙蝠侠 ","rus":"Бэтмен","note":"имя"},{"original":"蝙蝠侠","rus":"дубль"},{"original":"系统","translation":"Система"},{"original":" "}]},
            {"op":"glossary","project":project},{"op":"glossary","project":2},
            {"op":"replace_glossary","project":2,"items":[{"original":"蝙蝠侠","rus":"другое имя"}]},
            {"op":"glossary","project":project},
            {"op":"save_prompt","project":project,"name":"bad","text":" "},
            {"op":"edit_source","source":source,"index":999,"text":"missing"},
            {"op":"lifecycle","project":project,"value":"invalid"},
            {"op":"add_project","book":1,"url":"https://example.test/duplicate","title":"Duplicate","account":2,"count":0},
            {"op":"project","project":project},{"op":"chapters","source":source},
        ]
        # Append an editor/translation workflow to the previously accepted 36 operations.
        # All target payloads here are already prepared, not raw HTML parser inputs.
        commands.extend([
            {"op":"save_source","source":source,"items":[
                {"chapter_index":3,"chapter_title":"第三章","source_text":"新正文 🐼"},
                {"chapter_index":4,"chapter_title":"第四章","source_text":"","parse_status":"failed","parse_error":"missing"},
                {"chapter_index":5,"chapter_title":"第五章","source_text":"第五"},
                {"chapter_index":6,"chapter_title":"第六章","source_text":"第六"}]},
            {"op":"range","source":source,"start":2,"end":5,"saved":True},
            {"op":"by_indexes","source":source,"indexes":[5,1,5,0,4],"saved":True},
            {"op":"save_translations","source":source,"items":[
                {"chapter_index":3,"translated_html":"<p>Черновик</p>","translated_text":"Черновик"},
                {"chapter_index":3,"translated_html":"<p>Перевод три 🐼</p>","translated_text":"Перевод три 🐼","translation_source_hash":"source3","translation_quality":{"score":1},"translation_quality_status":"ok","translation_revision_id":7}]},
            {"op":"edit_translation","source":source,"index":3,"html":"<p>Ручная правка 🐼</p>","text":"Ручная правка 🐼"},
            {"op":"save_translations","source":source,"items":[
                {"chapter_index":3,"translated_html":"<p>НЕ затирать</p>","translated_text":"НЕ затирать"},
                {"chapter_index":5,"translated_html":"<p>Пять</p>","translated_text":"Пять"}]},
            {"op":"chapter","source":source,"index":3},
            {"op":"save_translations","source":source,"items":[
                {"chapter_index":5,"translated_html":"<p>Не менять</p>","translated_text":"Не менять"},
                {"chapter_index":999,"translated_html":"<p>Missing</p>","translated_text":"Missing"}]},
            {"op":"cleanup_translation","source":source,"index":5,"html":"<p>Пять исправлено</p>","text":"Пять исправлено"},
            {"op":"save_source","source":source,"items":[{"chapter_index":5,"chapter_title":"第五章","source_text":"更新"}]},
            {"op":"chapter","source":source,"index":5},
            {"op":"mark_failed","source":source,"indexes":[3,4,5,6,6,0],"error":"fixture provider error"},
            {"op":"retryable","source":source,"indexes":[]},
            {"op":"retryable","source":source,"indexes":[3,4,5,6]},
            {"op":"translated_texts","source":source},
            {"op":"clear_translation","source":source,"index":3},
            {"op":"save_translations","source":source,"items":[{"chapter_index":3,"translated_html":"<p>Повторный перевод</p>","translated_text":"Повторный перевод"}]},
            {"op":"save_translations","source":source,"items":[{"chapter_index":6,"translated_html":"<p>Шесть</p>","translated_text":"Шесть"}]},
            {"op":"retryable","source":source,"indexes":[]},
            {"op":"save_source","source":source,"items":[{"chapter_index":7,"source_text":"Не записывать"},{"chapter_index":0,"source_text":"invalid"}]},
            {"op":"clear_translation","source":source,"index":999},
            {"op":"chapters","source":source},
        ])
        commands.extend([
            {"op":"normalize_url","url":"HTTP://www.ixdzs8.com:80/read/345/12.html#anchor"},
            {"op":"url_identity","url":"https://www.example.test:8080/book//12/?q=1#x"},
            {"op":"normalize_url","url":"file:///C:/books//book%20one.epub?x=1"},
            {"op":"normalize_url","url":"file://server/share//book.txt"},
            {"op":"bind_source","project":project,"book":10,"url":"http://www.example.test/book/10/#fragment","domain":" EXAMPLE.TEST ","external_id":"10","toc":6},
            {"op":"get_source","source":source},
            {"op":"bind_source","project":project,"book":11,"url":"file:///C:/books/new.epub","domain":"local","external_id":"fixture","toc":0},
            {"op":"sources","project":project},
            {"op":"bind_source","project":project,"book":10,"url":"https://example.test/book/10","domain":"example.test","external_id":"10","toc":6},
            {"op":"lifecycle","project":project,"value":"active"},
            {"op":"due_sources","now":"2026-12-08T12:00:00+00:00","limit":3},
            {"op":"check_failure","source":source,"error":" 失败 ","checked":"2026-12-08T12:00:00+00:00","next":"2026-12-08T12:05:00+00:00","count":2},
            {"op":"check_success","source":source,"book":0,"toc":8,"hash":"toc8","new":2,"checked":"2026-12-08T12:05:00+00:00","next":"2026-12-08T13:00:00+00:00"},
            {"op":"get_source","source":source},
            {"op":"import_snapshots","source":source,"items":[{"chapter_index":3,"source_text":"原文 revised","normalized_source_text":"normalized","edited_source_text":"手动改","normalization_status":"done"},{"chapter_index":8,"chapter_title":"第八章","source_text":"第八章正文"}]},
            {"op":"chapter","source":source,"index":3},
            {"op":"import_snapshots","source":source,"items":[{"chapter_index":9,"source_text":"valid"},{"chapter_index":9,"source_text":"duplicate"}]},
            {"op":"get_source","source":source},
            {"op":"auto_state","project":project},
            {"op":"auto_cursor","project":project,"index":5,"rulate":102},
            {"op":"auto_cursor","project":project,"index":3,"rulate":99},
            {"op":"auto_state","project":project},
            {"op":"auto_cursor","project":project,"index":5,"rulate":103},
            {"op":"auto_create","plan":[{"project_id":project,"source_id":source,"start":6,"end":8}]},
            {"op":"auto_create","plan":[{"project_id":2}]},
            {"op":"auto_update","run":1,"patch":{"current_project_id":project,"current_stage":"translate","current_chapter":6,"status":"paused","last_error":"quota"}},
            {"op":"auto_status","run":1},
            {"op":"auto_active"},
            {"op":"auto_event","run":1,"project":project,"stage":" translate ","index":6,"level":" WARN ","message":" quota "},
            {"op":"auto_event","run":1,"project":project,"stage":"translate","index":6,"level":"info","message":" "},
            {"op":"auto_event","run":1,"project":project,"stage":"publish","index":7,"level":"info","message":"published"},
            {"op":"auto_events","run":1,"limit":1},
            {"op":"auto_events","run":1,"after":1,"limit":1000},
            {"op":"auto_finish","run":1,"cancelled":False},
            {"op":"auto_active"},
            {"op":"auto_create","plan":[{"project_id":2}]},
            {"op":"auto_finish","run":2,"cancelled":True},
            {"op":"auto_runs","limit":50},
            {"op":"auto_run","run":1},
        ])
        commands.extend([
            {"op":"save_source","source":source,"items":[
                {"chapter_index":10,"chapter_title":"Chapter 10","source_text":"甲"},
                {"chapter_index":11,"chapter_title":"Chapter 11","source_text":"乙"},
                {"chapter_index":12,"chapter_title":"Chapter 12","source_text":"丙"}]},
            {"op":"save_translations","source":source,"items":[
                {"chapter_index":n,"translated_html":f"<h1>Глава {n}</h1><p>Перевод главы 🐼</p>",
                 "translated_text":f"Глава {n}\nПеревод главы 🐼"} for n in (10,11,12)]},
        ])
        for index,remote,paid,delayed,terminal in [
            (6,501,True,True,"published"),(10,502,False,False,"failed"),
            (10,502,False,False,"published"),(11,0,False,True,"stopped"),
            (12,503,True,True,"published"),
        ]:
            commands.append(dict(op="publication_fixture",project=project,source=source,index=index,
                remote=remote,paid=paid,delayed=delayed,terminal=terminal))
        commands.extend([
            {"op":"edit_translation","source":source,"index":6,
             "html":"<h1>Глава 6. Новая версия</h1><p>Исправленный перевод главы.</p>",
             "text":"Глава 6. Новая версия\nИсправленный перевод главы."},
            dict(op="reupload_fixture",project=project,account=account,remote=501,file=False),
            dict(op="reupload_fixture",project=project,account=account,remote=502,file=True,
                 title="Глава 77. Файл",html="<p>Файловая замена 🐼</p>"),
        ])
        def remote_row(remote,order,title,number,paid=False,delayed=False):
            return dict(rulate_chapter_id=remote,toc_order=order,chapter_number=number,chapter_title=title,
                chapter_url=f"https://tl.rulate.ru/book/1/{remote}",is_paid=paid,is_delayed=delayed,
                scheduled_at="2027-01-01T10:00" if delayed else "",scheduled_text="1 января 2027 в 10" if delayed else "",chapter_status="3")
        snapshot=dict(chapters=[remote_row(501,1,"Глава 6",6),remote_row(503,2,"Глава 12",12,True,True),
            remote_row(504,3,"Пролог",None)],cover_url="https://tl.rulate.ru/i/book/1/2/3-220220.jpg",
            site_status="В работе",lifecycle_status="active",bookmark_count=17,genres=["Фэнтези","Приключения"],tags=[])
        commands.extend([
            dict(op="sync_toc",project=project,account=account,snapshot=snapshot),
            dict(op="sync_text",project=project,account=account,remote=504,success=False,error="fixture read error"),
            dict(op="sync_text",project=project,account=account,remote=504,success=True,html="<p>Сохранённый текст пролога.</p>"),
            dict(op="sync_toc",project=project,account=account,snapshot=dict(snapshot,genres=None,tags=None,bookmark_count=None)),
        ])
        commands.extend([
            dict(op="add_project",book=3,url="https://tl.rulate.ru/book/3",title="Реклама A",account=account,count=0),
            dict(op="add_project",book=4,url="https://tl.rulate.ru/book/4",title="Реклама B",account=account,count=0),
            dict(op="sync_toc",project=3,account=account,snapshot=dict(snapshot,chapters=[],cover_url="https://tl.rulate.ru/i/book/1/2/30-220220.jpg")),
            dict(op="sync_toc",project=4,account=account,snapshot=dict(snapshot,chapters=[],cover_url="https://tl.rulate.ru/i/book/1/2/40-220220.jpg")),
            dict(op="ad_pool",account=account,project=project),
            dict(op="ad_bulk",account=account,owners=[project],advertised=[3,4],position="last"),
            dict(op="ad_write",account=account,project=project,remote=501),
            dict(op="ad_counts",account=account,project=3),
            dict(op="ad_settings",account=account,changes=[dict(id=3,ad_title="Другое название")]),
            dict(op="ad_counts",account=account,project=project),
            dict(op="ad_settings",account=account,mode="new",minimum=4,changes=[dict(id=3,ads_is_new=True)]),
            dict(op="ad_pool",account=account,project=project),
            dict(op="ad_settings",account=account,changes=[dict(id=2,ad_title="wrong account")]),
            dict(op="ad_bulk",account=account,owners=[project],advertised=[3,4],position="first"),
        ])
        settings=dict(project_id=project,account_id=1,project_source_id=source,book_title="Первая книга",
            first_part_number=1,first_publish_at="2027-01-10T18:00",interval_days=2,
            access_mode="subscribers",subscription_level_id=1,char_limit=90000,max_chapters_per_part=2)
        boosty_rows=[dict(chapter_index=i,translated_text=f"Глава {i}\n\nТекст {i}",translated_html=f"<h2>Глава {i}</h2><p>Текст {i}</p>") for i in range(1,5)]
        commands.extend([
            dict(op="boosty_account",slug="fixture-creator",profile="fixture-profile"),
            dict(op="boosty_auth",account=1,status="authorized"),
            dict(op="boosty_levels",account=1,levels=[dict(name="Базовый",price_text="100 ₽",remote_key="level1"),dict(name="Премиум",price_text="200 ₽",remote_key="level2")]),
            dict(op="boosty_plan",settings=settings,rows=boosty_rows),
            dict(op="boosty_plan",settings=settings,rows=boosty_rows),
            dict(op="boosty_plan",settings=dict(settings,first_part_number=3),rows=boosty_rows),
            dict(op="boosty_upload",account=1,post=1,outcome="cancelled"),
            dict(op="boosty_upload",account=1,post=1,outcome="scheduled",url="https://boosty.to/fixture-creator/posts/abcdef1234"),
            dict(op="boosty_upload",account=1,post=1,outcome="interrupted"),
            dict(op="boosty_upload",account=1,post=2,outcome="interrupted"),
            dict(op="boosty_recover"),
            dict(op="boosty_posts",project=project),
            dict(op="boosty_retry",post=2),
            dict(op="boosty_upload",account=1,post=2,outcome="uncertain"),
            dict(op="boosty_retry",post=2),
            dict(op="boosty_upload",account=1,post=2,outcome="failed"),
            dict(op="boosty_levels",account=1,levels=[dict(name="Базовый",price_text="120 ₽",remote_key="level1")]),
            dict(op="boosty_levels",account=1,levels=[]),
        ])
        manager_url="https://boosty.to/fixture-creator/posts/abcdef5678"
        external=dict(op="boosty_external",project=project,slug="fixture-creator",url="https://boosty.to/fixture-creator/posts/abcdef9999",title="Книга(8)",part=8,first=7,last=8,confirmed=False,state="published")
        new_rows=[dict(chapter_index=5,translated_text="Глава 5\n\nТекст 5",translated_html="<h2>Глава 5</h2><p>Текст 5</p>")]
        commands.extend([
            dict(op="boosty_link",post=2,url=manager_url,slug="fixture-creator",confirmed=False,state="published"),
            dict(op="boosty_link",post=2,url=manager_url,slug="fixture-creator",confirmed=True,state="published"),
            dict(op="boosty_link",post=1,url=manager_url,slug="fixture-creator",confirmed=True,state="scheduled"),
            external,
            dict(external,part=9,first=9,last=10),
            dict(external,url="https://boosty.to/fixture-creator/posts/abcdef8888",part=9,first=8,last=9),
            dict(op="boosty_external_confirm",external=1),
            dict(op="boosty_external_list",project=project,account=1),
            dict(op="boosty_headers",project=project,account=1),
            dict(op="boosty_plan",settings=dict(settings,first_part_number=3),rows=new_rows),
            dict(op="boosty_reschedule",post=3,when="2037-01-10T18:00",now="2026-12-11T00:00"),
            dict(op="boosty_reschedule",post=1,when="2037-01-10T18:00",now="2026-12-11T00:00"),
            dict(op="boosty_delete",post=3),
            dict(op="boosty_delete",post=1),
            dict(op="boosty_headers",project=project,account=1),
        ])
        commands.extend([
            dict(op="boosty_summary"),
            dict(op="boosty_summary",owner=account),
            dict(op="boosty_summary",owner=999999),
            dict(op="boosty_overview"),
            dict(op="boosty_detail",project=project),
            dict(op="boosty_compact",values=[4,3,1,9,10,10,0,-1]),
            dict(op="boosty_compact",values=[]),
            dict(op="boosty_run",values=[9,1,3,2,1]),
            dict(op="boosty_run",values=[]),
        ])
        txt_row=dict(project_id=6,account_id=2,part_number=1,first_chapter_index=1,last_chapter_index=10,title="Книга; часть 1",body_text="Глава 1\n\nТекст\r\n\r\n林月 🐼",scheduled_at="2030-01-01T12:00",access_mode="subscribers",subscription_level_name="VIP 200 руб.",status="ready")
        txt_next=dict(txt_row,part_number=2,first_chapter_index=11,last_chapter_index=20,title="Книга, часть 2",status="preview")
        txt_options=dict(op="boosty_txt",book_title="Моя книга: начало / продолжение")
        commands.extend([
            dict(txt_options,rows=[txt_row]),
            dict(txt_options,rows=[txt_next,txt_row]),
            dict(txt_options,rows=[txt_row,txt_row]),
            dict(txt_options,rows=[dict(txt_row,account_id=99)]),
            dict(txt_options,rows=[dict(txt_row,body_text=" ")]),
            dict(txt_options,rows=[]),
        ])
        from hashlib import sha256
        def ready(index,body,**extra):
            return dict(chapter_index=index,chapter_title=f"Глава {index}",translated_text=body,translated_html=f"<p>{body}</p>",**extra)
        def import_ready(*items):
            return dict(op="import_ready",source=source,items=list(items))
        commands.extend([
            import_ready(ready(130,"Первый"),ready(141,"林月 🐼")),
            import_ready(ready(130,"Первый")),
            import_ready(ready(130,"Второй")),
            import_ready(ready(131,"Rollback"),ready(130,"Второй",on_conflict="replace",expected_translation_hash="stale")),
            import_ready(ready(130,"Второй",on_conflict="replace",expected_translation_hash=sha256("Первый".encode()).hexdigest())),
            import_ready(ready(131,"a"),ready(131,"b")),
            import_ready(ready(131,"")),
            import_ready(ready(131,"valid",on_conflict="bad")),
            import_ready(),
        ])
        preferences=dict(op="boosty_save_settings",project=project,account=1,start=130,part=17,limit=90000,
            access="subscribers",level=1,date="2031-02-01T18:05:42",interval=2,enabled=False)
        commands.extend([
            dict(op="boosty_get_settings",project=project),
            dict(op="boosty_require",project=2,account=1),
            dict(op="boosty_eligible",account=1),
            dict(op="boosty_eligible",account=999),
            preferences,
            dict(op="boosty_get_settings",project=project),
            dict(preferences,start=0),
            dict(preferences,account=999),
            dict(preferences,level=999),
            dict(op="boosty_account",slug="fixture-second",profile="fixture-second-profile"),
            dict(op="boosty_require",project=project,account=2),
            dict(op="boosty_eligible",account=2),
            dict(preferences,project=2,account=2,access="public",level=None,enabled=True),
            dict(op="boosty_assign",project=2,account=1),
            dict(op="boosty_get_settings",project=2),
            dict(op="boosty_get_settings",project=project),
        ])
        commands.extend(dict(op="desktop_projects",account=owner) for owner in [0,1,2,999999])
        expected=[];store=ProjectStore(py)
        for command in commands:
            try:expected.append({"ok":True,"value":normalize(run_python(store,command))})
            except (ValueError,RuntimeError,sqlite3.IntegrityError):
                store._conn.rollback()
                expected.append({"ok":False})
        store.close()
        result=subprocess.run([str(args.candidate.resolve()),str(rs)],input="".join(json.dumps(c,ensure_ascii=True)+"\n" for c in commands),encoding="utf-8",capture_output=True,timeout=60)
        assert result.returncode==0 and not result.stderr,result.stderr
        actual=[json.loads(line) for line in result.stdout.splitlines()]
        actual=[{"ok":True,"value":normalize(v["value"])} if v["ok"] else {"ok":False} for v in actual]
        assert len(actual)==len(expected)
        for i,(a,b) in enumerate(zip(actual,expected)):assert a==b,(commands[i],a,b)
        # Compare the summary before either database is reopened: Python startup
        # backfills summary rows for newly added projects on open.
        with closing(sqlite3.connect(py)) as a,closing(sqlite3.connect(rs)) as b:
            a.row_factory=b.row_factory=sqlite3.Row
            sql="SELECT * FROM project_runtime_summary ORDER BY project_id"
            left=normalize([dict(r) for r in a.execute(sql)])
            right=normalize([dict(r) for r in b.execute(sql)])
            assert left==right,("pre-reopen summary",left,right)
        reopened=ProjectStore(py)
        reopened.close()
        # Re-open the Rust-written DB using the real Python application.
        check=ProjectStore(rs)
        assert check.get_project(project)["account_id"]==account
        first=check.get_source_chapter(source,1)
        assert first["source_text"]=="原文 1" and first["edited_source_text"]==" 修订 🐼\n"
        assert first["translation_status"]=="stale" and first["translated_text"]=="Перевод"
        assert check.get_project_translation_prompt(project)=={"name":"__custom__","text":"Правила перевода"}
        assert check.get_project_translation_prompt(2)=={"name":"","text":""}
        assert check.get_source_chapter(source,3)["translated_text"]=="Повторный перевод"
        assert check.get_source_chapter(source,5)["translation_status"]=="stale"
        assert check.get_source_chapter(source,3)["translation_status"]=="stale"
        assert check.get_source_chapter(source,3)["edited_source_text"]=="手动改"
        assert check.get_automation_project_state(project)["last_auto_chapter_index"]==5
        assert check.get_automation_run(1)["status"]=="completed"
        assert check.get_source_chapter(source,7) is None
        check.close()
        tables=("rulate_accounts","projects","project_sources","source_chapters","project_glossary","automation_project_state","automation_runs","automation_run_events","rulate_chapters","source_rulate_links","project_runtime_summary","rulate_rescued_chapters","chapter_ads","chapter_ad_projects","boosty_accounts","boosty_subscription_levels","boosty_project_settings","boosty_posts","boosty_post_chapters","boosty_publish_events","boosty_external_posts")
        with closing(sqlite3.connect(py)) as a,closing(sqlite3.connect(rs)) as b:
            a.row_factory=b.row_factory=sqlite3.Row
            for table in tables:
                order="boosty_post_id, position" if table=="boosty_post_chapters" else "chapter_ad_id, position" if table=="chapter_ad_projects" else "project_id, rulate_chapter_id" if table=="rulate_rescued_chapters" else "project_id" if table in {"automation_project_state","project_runtime_summary","boosty_project_settings"} else "id"
                left=normalize([dict(r) for r in a.execute(f"SELECT * FROM {table} ORDER BY {order}")])
                right=normalize([dict(r) for r in b.execute(f"SELECT * FROM {table} ORDER BY {order}")])
                assert left==right,(table,left,right)
            assert b.execute("PRAGMA quick_check").fetchone()[0]=="ok"
        report={"status":"PASS","operations":len(commands),"errors_checked":sum(not r["ok"] for r in expected),"tables_compared":list(tables),"scope":"existing current Python schema, prepared chapter snapshots, standard URL identity and durable automation journal; no full file parser, live automation, HTML cleanup or GUI"}
    (args.out/"report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report))
    return 0
if __name__=="__main__":raise SystemExit(main())
