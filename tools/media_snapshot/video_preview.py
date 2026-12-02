"""Bind a manual DEV Pages build or restoration to immutable code and public data."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.request import Request, urlopen

from rollback_archive import live_head, need, verify

DEV = "malin-bg/bgzona-win-dev"
LAB = "malin-bg/bgzona-github-lab"
SOURCE = f"https://github.com/{DEV}.git"
PUBLIC = f"https://github.com/{LAB}.git"
WORKFLOW = f"{DEV}/.github/workflows/hugo.yml@refs/heads/main"
BASE_CODE = "a88bdffbe0196a17eded03f1d58dd016bf0b82e7"
BASE_DATA = "31a9cdd29dcb1fc6c47c8ebd1f7fa32b01a16e91"
BASE_CID = "83f543d6c04a55fccbcea7eb6cbb299d0b76f65db9967446df61c7c7eae52fce"
PREVIOUS_PREVIEW_DATA = "6dce848b337e5a0625a1ea61e13174b1237ad0b9"
PREVIOUS_PREVIEW_CID = "546204d4fbcd0b679907f5256b61c764d57f2c37891985b1566e9553c2a88a44"
DATA_ROOT = "05cfdeb41ca116dc07614906fbbdee9b3a597745"
PREVIEW_REF = "refs/heads/dev-video-acceptance"
CODE_REF = "refs/heads/dev-video-preview-code"
BASE_REF = "refs/heads/publisher-data"
PREVIEW = "rs4n-video-dev-pages"
RESTORE = "rs4n-video-dev-restore"


def hex_value(value, length):
    need(re.fullmatch(r"[a-f0-9]{%d}" % length, value or ""), "VIDEO_PIN_SHAPE")
    return value


def git(repo, *args):
    return subprocess.check_output(
        ["git","--no-optional-locks","-C",str(repo),*args], timeout=30
    ).decode().strip()


def version(commit, cid, preview):
    record = dict(schema=1,channel="dev",data_revision=commit,snapshot=cid)
    if preview:
        record["preview"] = True
    return record


def live_version():
    url = f"https://dev.bgzona.win/media-version.json?check={time.time_ns()}"
    with urlopen(Request(url, headers={"Cache-Control":"no-cache"}), timeout=12) as response:
        need(response.geturl() == url, "VIDEO_LIVE_ORIGIN")
        return json.loads(response.read(1025))


def pins(env, event, helper):
    need(env["GITHUB_REPOSITORY"] == DEV and env["GITHUB_REPOSITORY_ID"] == "1149689018"
         and env["GITHUB_ACTOR_ID"] == "252877943" and env["GITHUB_EVENT_NAME"] == "workflow_dispatch"
         and env["GITHUB_RUN_ATTEMPT"] == "1" and env["GITHUB_REF"] == "refs/heads/main"
         and env["GITHUB_WORKFLOW_REF"] == WORKFLOW
         and env["GITHUB_SHA"] == env["VIDEO_WORKFLOW_SHA"]
         and event["repository"]["id"] == 1149689018 and event["sender"]["id"] == 252877943,
         "VIDEO_DEV_AUTHORITY")
    code = hex_value(env["VIDEO_CODE_SHA"], 40)
    candidate = hex_value(env["VIDEO_DATA_SHA"], 40)
    video_cid = hex_value(env["VIDEO_CID"], 64)
    need(git(helper,"rev-parse","HEAD") == code,"VIDEO_CODE_CHECKOUT")
    inputs = event["inputs"]
    preview = inputs == {"input_trust":PREVIEW,"accepted_cid":video_cid}
    need(preview or inputs == {"input_trust":RESTORE,"accepted_cid":BASE_CID},"VIDEO_DEV_INPUT")
    live_head(SOURCE, "refs/heads/main", env["GITHUB_SHA"])
    live_head(SOURCE, CODE_REF, code)
    live_head(PUBLIC, BASE_REF, BASE_DATA)
    if preview:
        live_head(PUBLIC, PREVIEW_REF, candidate)
    return {
        "preview":preview,
        "code":code if preview else BASE_CODE,
        "data":candidate if preview else BASE_DATA,
        "cid":video_cid if preview else BASE_CID,
        "ref":PREVIEW_REF if preview else BASE_REF,
        "before":version(BASE_DATA,BASE_CID,False) if preview else version(candidate,video_cid,True),
    }


def build(workspace, work, helper, pin, env):
    from media_support import atomic, data

    renderer = helper if pin["preview"] else workspace / "video-restore"
    public = workspace / "video-public"
    need(git(renderer,"rev-parse","HEAD") == pin["code"],"VIDEO_RENDERER_PIN")
    need(git(public,"rev-parse","HEAD") == pin["data"]
         and git(public,"rev-list","--max-parents=0","HEAD") == DATA_ROOT
         and git(public,"remote","get-url","origin") in (PUBLIC,PUBLIC.removesuffix(".git")),
         "VIDEO_DATA_PIN")
    state = json.loads(git(public,"show","HEAD:state.json"))
    need(state["snapshot"] == pin["cid"] and state["baseline_complete"] is True,"VIDEO_CID_PIN")
    package = renderer / "tools/media_snapshot/git_snapshot"
    common = Path(os.path.commonpath((workspace,work)))
    need(common != Path(common.anchor), "VIDEO_WORKSPACE_SCOPE")
    rel = lambda path: os.path.relpath(path,package).replace("\\","/")
    policy = dict(schema=1,channel="dev",endpoint=rel(public/".git"),workspace=rel(common),
                  output_workspace=rel(work.parent),ref=pin["ref"],root=DATA_ROOT)
    atomic(package/"site-input-policy.json",data(policy))
    request = work.parent/"video-request.json"
    atomic(request,data(dict(data_commit=pin["data"],snapshot=pin["cid"],selection="CURRENT")))
    subprocess.run([sys.executable,"-B",str(renderer/"tools/media_snapshot/snapshot_delivery.py"),
                    "--site",str(renderer),"--request",str(request),"--work",str(work),
                    "--hugo",str(work.parent/"bgz-hugo/hugo")],timeout=180,check=True)
    receipt = json.loads((work/"receipt.json").read_bytes())
    seal = hex_value((work/"site-tree.sha256").read_text("ascii").strip(),64)
    acceptance = json.loads((work/"acceptance.json").read_bytes())
    expected_version = version(pin["data"],pin["cid"],pin["preview"])
    need(receipt["status"]=="LOCAL_BUILD_ACCEPTANCE_SEAL_PASS" and receipt["deployed"] is False
         and receipt["public_tree_sha256"]==seal and receipt["version"]==expected_version
         and acceptance["status"]=="PASS" and acceptance["published"]==(56 if pin["preview"] else 52),
         "VIDEO_BUILD_RECEIPT")
    with open(env["GITHUB_OUTPUT"],"a",encoding="ascii") as output:
        output.write(f"seal={seal}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase",choices=("build","verify"))
    args = parser.parse_args()
    env = os.environ
    workspace = Path(env["GITHUB_WORKSPACE"]).resolve()
    work = Path(env["RUNNER_TEMP"]).resolve()/"video-dev"
    helper = workspace/"video-control"
    pin = pins(env,json.loads(Path(env["GITHUB_EVENT_PATH"]).read_bytes()),helper)
    current = live_version()
    same_preview = pin["preview"] and current == version(pin["data"],pin["cid"],True)
    previous_preview = current == version(PREVIOUS_PREVIEW_DATA,PREVIOUS_PREVIEW_CID,True)
    need(current==pin["before"] or same_preview or previous_preview,"VIDEO_LIVE_BEFORE_CHANGED")
    if args.phase == "build":
        build(workspace,work,helper,pin,env)
    else:
        need(re.fullmatch(r"[1-9][0-9]+",env["VIDEO_ARTIFACT_ID"]),"VIDEO_ARTIFACT_ID")
        seal = hex_value(env["VIDEO_SITE_SEAL"],64)
        verify(work.parent/"video-download/artifact.tar",pin["data"],pin["cid"],seal,count=None,
               expected_version=version(pin["data"],pin["cid"],pin["preview"]))
        print("DEV_VIDEO_PAGES_ARTIFACT_VERIFIED", pin["cid"], seal)


if __name__ == "__main__":
    main()
