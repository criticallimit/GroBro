"""Run the actual embedded UI rendering code when Node is available (CI)."""

from pathlib import Path
import shutil
import subprocess

import pytest

from grobro.ha.battery_ingress import _INDEX_HTML


@pytest.mark.skipif(shutil.which("node") is None, reason="Node required for JavaScript UI checks")
def test_ingress_overview_rendering():
    result = subprocess.run(
        [shutil.which("node"), str(Path(__file__).with_name("ingress_overview.test.cjs"))],
        input=_INDEX_HTML, text=True, encoding="utf-8", capture_output=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="Node required for JavaScript UI checks")
def test_cloud_download_executes_real_handler():
    result = subprocess.run(
        [shutil.which("node"), "-e", r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const html = fs.readFileSync(0, "utf8");
const start = html.indexOf("async function downloadCloudTraffic(){");
const end = html.indexOf("async function loadLogs(){", start);
assert(start >= 0 && end > start);
const button = {disabled:false};
let clicked = false, fetched = false, revoked = false;
const anchor = {click(){clicked=true;},remove(){}};
const context = {
    document: {
        getElementById(id) {
            assert(html.includes('id="'+id+'"'), "Missing DOM ID: "+id);
            assert.equal(id,"cloud-traffic-download");
            return button;
        },
        createElement(tag){assert.equal(tag,"a");return anchor;},
        body:{append(){}}
    },
    apiUrl(s){return "/ingress/"+s;},
    fetch: async (url)=> {
        assert.equal(url,"/ingress/api/cloud-traffic");
        assert.equal(button.disabled,true);
        fetched=true;
        return {ok:true,blob:async()=>({})};
    },
    URL:{createObjectURL(){return "blob:test";},revokeObjectURL(){revoked=true;}},
    setTimeout(fn){fn();}
};
(async()=>{
    vm.createContext(context);
    vm.runInContext(html.slice(start,end),context);
    await context.downloadCloudTraffic();
    assert(fetched && clicked && revoked);
    assert.equal(button.disabled,false);
    assert(anchor.download.endsWith(".zip"));
    context.fetch=async()=>({ok:false,json:async()=>({error:"no capture"})});
    context.l=(o)=>o.en;
    await assert.rejects(context.downloadCloudTraffic(),/no capture/);
    assert.equal(button.disabled,false);
})().catch(error=>{console.error(error);process.exitCode=1;});
"""], input=_INDEX_HTML, text=True, encoding="utf-8", capture_output=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
