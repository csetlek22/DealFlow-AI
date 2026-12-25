"""Exercise the actual extension scripts against a local LinkedIn DOM fixture."""
import json
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
EXT = Path(__file__).resolve().parents[1] / "src" / "extension"


def test_messaging_sync():
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body="""
            <ul class="msg-conversations-container__conversations-list"></ul>
            <a class="msg-thread__link-to-profile" href="/in/test/?trk=x">Test</a>
            <div class="msg-s-message-list">
              <div class="msg-s-event-listitem"><p>Hello</p><time>10:00</time></div>
            </div>
            <button id="sync-button"></button><button id="snapshot-button"></button>
            <div id="status"></div>
        """))
        page.goto("https://www.linkedin.com/messaging/thread/test")
        page.evaluate("""config => {
          for (let i = 0; i < 22; i++) {
            document.querySelector('ul').insertAdjacentHTML('beforeend',
              '<li class="msg-conversation-listitem"><h3 class="msg-conversation-listitem__participant-names">Test ' +
              i + '</h3><time>' + (i < 2 ? '10:00' : 'Dec 15') + '</time></li>');
          }
          document.querySelector('li').classList.add('msg-conversation-listitem--active');
          window.chrome = {}; window.state = {};
          window.handlers = [];
          window.posts = [];
          window.fetch = async (url, options) => {
            if (url === 'config.json') return Response.json(config);
            if (url.endsWith('/sync')) {
              posts.push(JSON.parse(options.body));
              return Response.json(window.reply || {saved: 1, duplicates: 0});
            }
            return Response.json({ideas: [{status:'active', name:'Unrelated'}]});
          };
          const tab = {id:1, url:location.href, status:'complete'};
          chrome.storage = {local:{get:(_, cb)=>cb(state), set:v=>Object.assign(state,v)}};
          chrome.tabs = {onUpdated:{addListener(){}, removeListener(){}}, onRemoved:{addListener(){}},
            query:(_, cb)=>cb([tab]), get:(_, cb)=>cb(tab),
            sendMessage:(_, msg, cb)=>handlers[1](msg, {}, cb)};
          chrome.scripting = {executeScript:async()=>{}};
          chrome.notifications = {create(){}};
          chrome.runtime = {getURL:path=>path, onMessage:{addListener:fn=>handlers.push(fn)},
            sendMessage:(msg, cb)=>handlers[0](msg, {tab}, cb)};
        }""", json.loads((EXT / "config.json").read_text()))
        for script in ("background.js", "content.js", "popup.js"):
            page.add_script_tag(path=EXT / script)
        page.evaluate("document.dispatchEvent(new Event('DOMContentLoaded'))")
        page.click("#sync-button")
        page.wait_for_function("!document.querySelector('#sync-button').disabled")
        assert page.evaluate("__dealflow_content_script.readConversationList(state.dealflow_config).then(c=>c.length)") == 22
        assert page.evaluate("posts[0].participant_linkedin_url") == "https://www.linkedin.com/in/test"
        assert "1 yeni mesaj" in page.inner_text("#status")
        page.click("#sync-button")
        page.wait_for_function("!document.querySelector('#sync-button').disabled")
        assert "güncel" in page.inner_text("#status")
        assert page.evaluate("posts.length") == 1

        # A second bubble in the same minute must reach the backend.
        page.evaluate("""() => {
          document.querySelector('.msg-s-message-list').insertAdjacentHTML('beforeend',
            '<div class="msg-s-event-listitem"><p>Second</p><time>10:00</time></div>');
          window.reply = {saved: 0, duplicates: 0};
        }""")
        page.click("#sync-button")
        page.wait_for_function("!document.querySelector('#sync-button').disabled")
        assert "eşleştirilemedi" in page.inner_text("#status")
        page.evaluate("window.reply = {saved: 0, duplicates: 1}")
        page.click("#sync-button")
        page.wait_for_function("!document.querySelector('#sync-button').disabled")
        assert page.evaluate("posts.length") == 3
        assert "2 mesaj zaten kayıtlı" in page.inner_text("#status")
        page.evaluate("""() => {
          document.querySelector('.msg-thread__link-to-profile').href = 'https://example.org/in/wrong';
          document.querySelector('li time').setAttribute('datetime', '2000-01-01');
        }""")
        assert page.evaluate("__dealflow_content_script.getActiveConversation().participant_linkedin_url") is None
        assert page.evaluate("__dealflow_content_script.readConversationList(state.dealflow_config).then(c=>c.length)") == 21
        browser.close()

def test_linkedin_controls_group_placeholders_and_slug():
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body="""
          <ul class="msg-conversations-container__conversations-list">
            <li class="msg-conversation-listitem msg-conversation-listitem--active">
              <h3 class="msg-conversation-listitem__participant-names"></h3>
              <span class="msg-conversation-card__participant-names">A Test</span>
            </li>
            <li class="msg-conversation-listitem"><img alt="Multiple recipients"></li>
            <li class="msg-conversation-listitem" aria-busy="true"></li>
          </ul>
          <a class="msg-thread__link-to-profile" href="/in/ACoAA123456789">A Test</a>
          <div class="msg-s-message-list">
            <div class="msg-s-event-listitem"><button>👏</button><time>11:10</time></div>
            <div class="msg-s-message-group msg-s-message-group--outgoing">
              <div class="msg-s-event-listitem">
                <div class="msg-s-event-listitem__message-bubble">
                  <button>👏</button><span role="button">Emoji Klavyesini Aç</span>
                  <p class="msg-s-event-listitem__body">Merhaba<br>İkinci satır</p>
                </div><time>11:11</time>
              </div>
            </div>
            <div class="msg-s-message-group">
              <a class="msg-s-message-group__profile-link" href="/in/a-test/">A Test</a>
              <div class="msg-s-event-listitem"><p class="msg-s-event-listitem__body">👏</p><time>11:12</time></div>
            </div>
          </div>
        """))
        page.goto("https://www.linkedin.com/messaging/thread/test")
        page.evaluate("window.fetch=async()=>Response.json({}); window.chrome={runtime:{onMessage:{addListener(){}}}}")
        page.add_script_tag(path=EXT / "content.js")
        result = page.evaluate("""async () => {
          const api = window.__dealflow_content_script, counts = {};
          const rows = await api.readConversationList({}, counts);
          return {rows, counts, active:api.getActiveConversation(), messages:api.readMessages()};
        }""")
        assert [m["text"] for m in result["messages"]] == ["Merhaba\nİkinci satır", "👏"]
        assert result["messages"][0]["is_outgoing"]
        assert result["active"]["participant_linkedin_url"] == "https://www.linkedin.com/in/a-test"
        assert [r["participant_name"] for r in result["rows"]] == ["A Test", "Multiple recipients"]
        assert result["counts"]["loading"] == 1
        hydrated = page.evaluate("""async () => {
          const list = document.querySelector("ul");
          list.style.cssText = "height:70px;overflow:auto";
          for (const row of list.children) row.style.height = '90px';
          list.onscroll = () => {
            if (list.scrollTop > 0) list.lastElementChild.innerHTML = "<h3>Lazy contact</h3>";
          };
          const messages = document.querySelector(".msg-s-message-list");
          messages.innerHTML = ['','msg-s-event-listitem--other'].map((cls,i) =>
            '<div data-event-urn="urn:' + i + '" class="msg-s-event-listitem ' + cls + '">' +
            '<a class="msg-s-event-listitem__link">Name</a><p>Hello</p><time>10:00</time></div>'
          ).join("");
          const api = window.__dealflow_content_script;
          const rows = await api.readConversationList({});
          return [rows.length, list.scrollTop, api.readMessages().map(m => m.is_outgoing)];
        }""")
        assert hydrated == [3, 0, [True, False]]
        sequence = page.evaluate("""() => {
          const list = document.querySelector('.msg-s-message-list');
          list.innerHTML = '<div class="msg-s-event-listitem" data-event-urn="a">' +
            '<a class="msg-s-event-listitem__link">User profilini göster</a>' +
            '<p>Hello</p><time>08:30</time></div>' +
            '<div class="msg-s-event-listitem" data-event-urn="b"><p>Again</p></div>';
          return window.__dealflow_content_script.readMessages().map(m =>
            [m.sender, m.is_outgoing, m.timestamp]);
        }""")
        assert sequence == [["User", True, "08:30"], ["User", True, "08:30"]]
        shared = page.evaluate("""() => {
          document.querySelector('.msg-s-message-list').innerHTML =
            '<div class="msg-s-event-listitem" data-event-urn="s">' +
            '<a href="/feed/update/urn:li:activity:123/?trk=sample">Post</a></div>';
          return window.__dealflow_content_script.readMessages()[0].text;
        }""")
        assert shared == "Paylaşılan gönderi: https://www.linkedin.com/feed/update/urn:li:activity:123/"
        browser.close()


@pytest.mark.parametrize("alternate", [True, False])
def test_bulk_sync_waits_for_new_messages_and_restores_thread(alternate):
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body="""
          <ul class="msg-conversations-container__conversations-list">
            <button>Daha fazla görüşme yükle</button>
          </ul>
          <div class="msg-s-message-list"></div>
        """))
        page.goto("https://www.linkedin.com/messaging/thread/1")
        page.evaluate("""() => {
          window.posts = [];
          window.fetch = async()=>Response.json({});
          window.chrome = {runtime:{onMessage:{addListener(){}}, sendMessage:async msg=>{
            if (msg.type==="INBOX_FINISHED") {window.finished=msg.result; return {}}
            posts.push(msg.data); return {saved:1};
          }}};
          const list=document.querySelector('ul');
          function render(i) {
            document.querySelector('.msg-s-message-list').innerHTML =
              '<div class="msg-s-event-listitem" data-event-urn="e'+i+'"><p>message '+i+'</p><time>11:00</time></div>';
          }
          function append(i) {
            const row=document.createElement('li');
            row.className='msg-conversation-listitem';
            row.innerHTML='<div class="msg-conversation-listitem__link"><h3>Same Name</h3></div>';
            if (i===1) row.classList.add('msg-conversation-listitem--active');
            row.onclick=()=>{
              list.querySelector('.msg-conversation-listitem--active').classList.remove('msg-conversation-listitem--active');
              row.classList.add('msg-conversation-listitem--active');
              history.replaceState({},'', '/messaging/thread/'+i);
              setTimeout(()=>render(i),400);
            };
            list.append(row);
          }
          append(1);append(2);render(1);
          list.querySelector('button').onclick=e=>{append(3);e.target.remove()};
        }""")
        for script in ("bulk.js", "content.js"):
            page.add_script_tag(path=EXT / script)
        if alternate:
            page.evaluate("""() => {
              const list = document.querySelector("ul");
              list.className = "";
              list.setAttribute("role", "list");
              list.setAttribute("aria-label", "Görüşmeler");
              list.querySelectorAll("li").forEach((row,i) => {
                row.className = "";
                row.setAttribute("role","listitem");
                const a = document.createElement("a");
                a.href = "/messaging/thread/"+(i+1);
                a.innerHTML = row.firstChild.innerHTML;
                a.onclick = e => e.preventDefault();
                row.replaceChildren(a);
                row.onclick = () => {
                  list.querySelectorAll("a").forEach(link => link.removeAttribute("aria-current"));
                  a.setAttribute("aria-current","page");
                  history.replaceState({}, "", a.href);
                  document.querySelector(".msg-s-message-list").innerHTML =
                    '<div class="msg-s-event-listitem"><p>message '+(i+1)+'</p><time>11:00</time></div>';
                };
              });
              list.querySelector("a").click();
              list.querySelector("button").remove();
            }""")
            assert page.evaluate("__dealflow_content_script.findConversationItems().length") == 2
        page.evaluate("__dealflow_bulk('SYNC_ALL')")
        page.wait_for_function("!__dealflow_bulk('SYNC_STATUS').running", timeout=12000)
        assert page.evaluate("posts.map(r=>[r.conversation_url.split('/').pop(),r.messages[0].text])") == [
            [str(i), f"message {i}"] for i in range(1, 3 if alternate else 4)
        ]
        assert page.evaluate("finished.processed") == (2 if alternate else 3)
        assert page.evaluate("!!finished.importId && posts.every(p=>p.import_id===finished.importId)")
        assert page.url.endswith("/1")
        browser.close()

@pytest.mark.parametrize("manual", [True, False])
def test_daily_import_starts_once_and_requests_review(manual):
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.evaluate("""() => {
          window.chrome = {}; window.state = {}; window.actions = [];
          Date.prototype.getHours = () => 10;
          window.fetch = async url => {
            if (url.endsWith("/process")) actions.push("process");
            return Response.json({automation_ready:true});
          };
          const tab = {id:1,url:"https://www.linkedin.com/messaging/",status:"complete"};
          chrome.storage = {local:{get:(_,cb)=>cb?cb(state):Promise.resolve(state),
                                   set:async v=>Object.assign(state,v)}};
          chrome.tabs = {onUpdated:{addListener(){},removeListener(){}},onRemoved:{addListener(){}},
            query:(_,cb)=>cb([]),create:async opts=>{actions.push(opts.active?"foreground":"open");return tab},
            get:(_,cb)=>cb(tab),sendMessage:(_,msg,cb)=>{actions.push(msg.type);window.sent=msg;cb({running:true})}};
          chrome.scripting = {executeScript:async()=>{}};
          chrome.runtime = {getURL:path=>path,onMessage:{addListener:f=>window.internal=f},
                            onMessageExternal:{addListener:f=>window.externalCall=f}};
          chrome.alarms = {create:async()=>{},clear:async()=>{},onAlarm:{addListener:f=>window.tick=f}};
        }""")
        page.add_script_tag(path=EXT / "background.js")
        if manual:
            page.evaluate("""() => new Promise(done => externalCall(
              {type:"SET_LIMITS",limits:{threads:5,messages:3}},
              {origin:"http://localhost:3000"},done))""")
            result = page.evaluate("""async () => await new Promise(done =>
                externalCall({type:"TRIGGER_SYNC"},{origin:"http://localhost:3000"},done))""")
            assert result.get("running"), result
            assert page.evaluate("actions") == ["foreground", "SYNC_ALL"]
            assert page.evaluate("sent.limits") == {"threads":5,"messages":3}
            browser.close()
            return
        assert page.evaluate("""async () => {
          const alarm = {name:"dealflow-daily"};
          await tick(alarm);
          if (actions.length) throw Error("unexpected automatic read");
          await new Promise(done=>externalCall({type:"ENABLE_AUTOMATION"},{origin:"http://localhost:3000"},done));
          await tick(alarm); await tick(alarm);
          await new Promise(done=>internal({type:"INBOX_FINISHED",result:{processed:3}},{},done));
          return actions;
        }""") == ["open", "SYNC_ALL", "process"]
        browser.close()

def test_recent_limits_skip_broken_rows_without_scrolling_history():
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="""
            <ul class="msg-conversations-container__conversations-list"></ul>
            <div class="msg-s-message-list" style="height:20px;overflow:auto"></div>"""))
        page.goto("https://www.linkedin.com/messaging/thread/1")
        page.evaluate("""() => {
          window.posts = [];
          window.chrome = {runtime:{onMessage:{addListener(){}}, sendMessage:async msg=>{
            if(msg.type==="INBOX_THREAD") posts.push(msg.data);
            return {saved:1};
          }}};
          window.fetch = async()=>Response.json({});
          const list=document.querySelector("ul");
          for(let i=1; i<=12; i++) {
            const row=document.createElement("li");
            row.className="msg-conversation-listitem";
            row.innerHTML='<a href="/messaging/thread/'+i+'"><h3>Person '+i+'</h3></a>';
            row.onclick=e=>{
              e.preventDefault();
              list.querySelectorAll("a").forEach(a=>a.removeAttribute("aria-current"));
              row.firstChild.setAttribute("aria-current","page");
              history.replaceState({}, "", "/messaging/thread/"+i);
              document.querySelector(".msg-s-message-list").innerHTML =
                Array.from({length:15},(_,j)=>'<div class="msg-s-event-listitem" data-event-urn="'+i+'-'+j+'"><p>Line '+j+'</p><time>11:00</time></div>').join("");
            };
            list.append(row);
          }
          list.querySelector("a").click();
        }""")
        for script in ("bulk.js", "content.js"):
            page.add_script_tag(path=EXT / script)
        page.evaluate("__dealflow_bulk('SYNC_ALL')")
        page.wait_for_function("!__dealflow_bulk('SYNC_STATUS').running", timeout=20000)
        assert page.evaluate("posts.length") == 10
        assert page.evaluate("posts[0].messages.length") == 10
        assert page.evaluate("posts[0].messages[0].text") == "Line 5"
        page.evaluate("""() => {
          posts.length=0;
          document.querySelectorAll("li").forEach((li,i)=>{if(i<3)li.replaceChildren()});
          __dealflow_bulk("SYNC_ALL", {threads:4,messages:2});
        }""")
        page.wait_for_function("!__dealflow_bulk('SYNC_STATUS').running", timeout=16000)
        state = page.evaluate("__dealflow_bulk('SYNC_STATUS')")
        assert state["failed"] == 3 and state["total"] == 4 and state["processed"] == 1
        assert not state["error"]
        assert page.evaluate("posts[0].messages.length") == 2
        browser.close()
