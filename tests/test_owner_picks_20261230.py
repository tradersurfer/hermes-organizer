"""Three rules the owner chose on 2026-12-30, after the run of 2026-12-29.

1. A picture is a Crypto Transaction only if it shows a real transaction.
2. A file whose name is already clear keeps it; only a folder is suggested.
3. Files from a Google Drive folder stay inside that folder.

All names and texts here are made up.
"""
import json

import pytest
from PIL import Image

from hermes_organizer import workspace
from hermes_organizer.classifier import classify
from hermes_organizer.naming import has_clear_name
from hermes_organizer.proposals import (
    build_approvals, build_proposals, match_approvals, proposal_hash)
from test_dashboard import _run, api, data_dir  # noqa: F401
from test_run_20261229 import TEXT, _drive, _fill, _scan, tools  # noqa: F401

# ------------------------------------------------ 1. a real transaction

REAL = {
    "order filled": "Crypto Order Filled\nYour order to buy $11.11 worth of "
                    "BTC has been filled at an average price of $75,021.95",
    "jammed words": "CryptoOrderFilled Yourordertobuy$11.11worthof BTChas"
                    "beenfilledatanaveragepriceof$75,021.95 bitcoin",
    "order details": "Kraken Order details BTC Status: Closed Filled 0.01 BTC"
                     " Fee: $0.26 Order ID: OABC12-XYZ34 bitcoin",
    "exchange receipt": "Coinbase\nBought BTC\n+0.00123 BTC\nStatus Completed"
                        "\nNetwork fee $0.52\nPayment method Checking",
    "you bought": "Cash App\nYou bought $50.00 of bitcoin\nBTC",
    "wallet send": "Bitcoin wallet\nYou sent 0.015 BTC\nblockchain",
    "explorer": "Bitcoin blockchain\nTransaction ID: 4a5e1e4baab89f3a32518a8"
                "8c31bc87f\nBTC",
    "confirmations": "BTC wallet Bitcoin\n6 confirmations\nFee: 0.00002 BTC",
    "your withdrawal": "Bitcoin exchange\nYour withdrawal of 0.5 BTC is "
                       "complete",
}
ONLY_ABOUT_IT = {
    "headline": "Bitcoin is up. BTC",
    "coin photo": "SUISSE\nOUNCE\nBitcoin\nBTC",
    "company news": "BREAKING: Big Company bought 1,229 BTC for $108.8 million"
                    " at an average price of $88,568 per bitcoin",
    "whale alert": "2,000 BTC moved from unknown wallet to an exchange. "
                   "Bitcoin whale sent $180,000,000",
    "price chart": "Bitcoin price BTC $94,120.55 +3.2% 24h exchange volume",
    "ad": "Buy bitcoin with Cash App. Crypto wallet for everyone",
    "what if": "If you bought $100 of bitcoin in 2010 you would have millions "
               "of BTC gains",
    "what if 2": "You bought $100 of Bitcoin in 2012. Today BTC is here",
    "fees news": "Bitcoin transaction fees hit $60 as BTC demand is confirmed",
    "lesson": "Your bitcoin transaction is confirmed when miners add it to "
              "the blockchain. BTC",
    "politics": "New executive order completed the bitcoin reserve. BTC",
    "question": "Have you bought $100 of bitcoin yet? BTC",
    "mining": "Bitcoin mining: transaction fees: 0.12 BTC, 144 confirmations",
    "sell-off": "Bitcoin market sell-off. BTC average price $80,000. crypto",
}


@pytest.mark.parametrize("text", REAL.values(), ids=REAL)
def test_a_real_transaction_is_still_filed(text):
    found = classify("x.png", text)
    assert found.subcategory == "Crypto Transaction"
    assert found.confidence >= 0.60 and found.held_back is None


@pytest.mark.parametrize("name", ["x.png", "btc crypto news.png"])
@pytest.mark.parametrize("text", ONLY_ABOUT_IT.values(), ids=ONLY_ABOUT_IT)
def test_a_picture_only_about_bitcoin_goes_to_a_person(text, name):
    found = classify(name, text)
    assert found.subcategory == "Requires_Human_Review"
    assert found.confidence < 0.60
    assert found.best_guess == "Crypto Transaction"
    assert "transaction" in found.held_back


def test_the_rule_does_not_touch_other_kinds():
    found = classify("x.png", "INVOICE #22 Bill to Acme. Balance due $90. "
                              "Pay in bitcoin")
    assert found.subcategory == "Invoice" and found.held_back is None


def test_the_page_says_why_a_bitcoin_picture_was_held(api, tools, tmp_path):  # noqa: F811
    _scan(tools, folder=str(_fill(tmp_path / "in")))
    rows = {r["original_name"]: r for r in _run(api.get_board())["rows"]}
    assert rows["bitcoin buying.jpg"]["status"] == "review"
    assert "transaction" in rows["bitcoin buying.jpg"]["held_back"]
    assert rows["two companies.webp"]["held_back"] is None


# ------------------------------------------------ 2. clear names stay

CLEAR = [
    "bitcoin buying.jpg", "gold btc (1).png", "logo.jpg", "strk.png",
    "kitchen remodel quote.pdf", "MutualNDA.pdf", "invoice 1042.pdf",
    "receipt 2026-10-12.jpg", "bank statement march 2026.pdf",
    "property tax.pdf", "IMG_4412 mom birthday cake.jpg",
    "Q3 sales deck.png", "harbor-chart_v2.PNG", "оплата счета.png", "領収書.png",
    "Screenshot of the kitchen leak.png",
    "2026-11-12_Receipt_Harborview.png", "covid19 card.jpg",
]
NOT_CLEAR = [
    "IMG_0042.jpg", "IMG-20261111-WA0001.jpg", "IMG_0042_receipt.png",
    "IMG_0101_crypto.png", "DSC01234.JPG", "PXL_20261111_113832.jpg",
    "Screenshot 2026-11-11 113832.png", "Screen Shot 2026-11-11 at 1.02.png",
    "Screenshot_20261111-113832_Chrome.png",
    "Screenshot_2026-11-11-11-38-32-123_com.example.android.jpg",
    "scan_0007.pdf", "Scan Nov 12, 2026.pdf", "CamScanner 11-12-2026.jpg",
    "attachment (9).jpg", "image.png", "image (3).png", "images.jpeg",
    "download (2).jpg", "unnamed.png", "Untitled.png", "document.pdf",
    "photo_2026-11-11_11-38-32.jpg", "WhatsApp Image 2026-11-11 at 11.38.jpg",
    "FB_IMG_1699999999999.jpg", "received_123456789.jpeg", "1000012345.jpg",
    "3f2a9c1e-7b1d-4c22-9a1b-0f3e2d1c4b5a.png", "a8f3c9d2e1b04477.png",
    "GqXy1ZrXkAAbcde.jpg", "GqXyZrXkAAbcdeF.jpg", "x.png", "receipt.png",
    "invoice (12).pdf", "Copy of IMG_1234.jpg", "960x0.jpg", "file.png",
    "Annotation 2026-11-11 113832.png", "DJI_0001.JPG", "Slide1.PNG",
    "Bildschirmfoto 2026-11-11.png", "istockphoto-1234567.jpg",
    "#unorganized 12.png", "ChatGPT Image Nov 3, 2026, 04_12_33 PM.png",
]


@pytest.mark.parametrize("name", CLEAR)
def test_a_clear_name_is_recognised(name):
    assert has_clear_name(name)


@pytest.mark.parametrize("name", NOT_CLEAR)
def test_an_automatic_name_is_not_clear(name):
    assert not has_clear_name(name)


def _paid(tools, tmp_path, *names):  # noqa: F811
    """A scan of made-up receipts with these names."""
    folder = tmp_path / "in"
    folder.mkdir()
    for n, name in enumerate(names):
        Image.new("RGB", (32, 32), (n, 1, 1)).save(folder / name)
        TEXT[name] = "Receipt\nsubtotal\ntotal 03/02/2026 Harborview"
    try:
        return folder, _scan(tools, folder=str(folder))
    finally:
        for name in names:
            del TEXT[name]


def test_only_a_folder_is_suggested_for_a_clear_name(api, tools, tmp_path):  # noqa: F811
    _folder, out = _paid(tools, tmp_path, "Lunch with the board.png", "IMG_7.png")
    named = {r["metadata"]["original_name"]: r for r in out["results"]}
    kept = named["Lunch with the board.png"]
    assert kept["proposed_filename"] == "Lunch with the board.png"
    assert kept["target_folder_path"] == "/Finance/Receipts/2026/"
    assert named["IMG_7.png"]["proposed_filename"].startswith("2026-03-02_")
    rows = {r["original_name"]: r for r in _run(api.get_board())["rows"]}
    assert rows["Lunch with the board.png"]["status"] == "proposed"


def test_a_kept_name_moves_and_comes_back(tools, tmp_path):  # noqa: F811
    folder, out = _paid(tools, tmp_path, "Lunch with the board.png")
    ok = json.loads(tools.organizer_approve({
        "proposals_path": out["proposals_path"], "approvals_path": "yes.json",
        "approved_file_ids": [out["results"][0]["metadata"]["file_id"]]}))
    args = {"proposals_path": out["proposals_path"],
            "approvals_path": ok["approvals_path"], "execute": True}
    ask = tools.approval_request("organizer_execute", args)
    assert "wants to move 1 file" in ask["message"]
    assert ("Lunch with the board.png keeps its name (into "
            "/Finance/Receipts/2026/)") in ask["message"]
    done = json.loads(tools.organizer_execute(args, approved_in_pane=True))
    there = folder / "Finance" / "Receipts" / "2026" / "Lunch with the board.png"
    assert done["mode"] == "executed" and there.is_file()
    assert all(v["ok"] for v in done["verification"])
    json.loads(tools.organizer_rollback(
        {"log_path": done["log_path"], "execute": True}, approved_in_pane=True))
    assert (folder / "Lunch with the board.png").is_file()


def test_a_kept_name_never_lands_on_another_file(tools, tmp_path):  # noqa: F811
    taken = tmp_path / "in" / "Finance" / "Receipts" / "2026"
    folder = tmp_path / "in"
    taken.mkdir(parents=True)
    for place in (folder, taken):
        Image.new("RGB", (32, 32), "red").save(place / "board lunch.png")
    TEXT["board lunch.png"] = "Receipt\nsubtotal\ntotal 03/02/2026"
    try:
        out = _scan(tools, folder=str(folder))
    finally:
        del TEXT["board lunch.png"]
    assert out["results"][0]["proposed_filename"] == "board lunch_2.png"


# ------------------------------------------------ 3. Drive stays inside


def _drive_plan(tools, tmp_path, data_dir, monkeypatch, **extra):  # noqa: F811
    monkeypatch.setitem(TEXT, "gold btc (1).png",
                        "Bitcoin\nBTC\nYou bought $50.00 of bitcoin")
    _drive(data_dir, _fill(tmp_path / "in"), monkeypatch)
    out = _scan(tools, drive_folder_id="in")
    ids = [r["metadata"]["file_id"] for r in out["results"]
           if r["proposed_filename"]]
    ok = json.loads(tools.organizer_approve({
        "proposals_path": out["proposals_path"], "approvals_path": "yes.json",
        "approved_file_ids": ids}))
    return out, {"proposals_path": out["proposals_path"],
                 "approvals_path": ok["approvals_path"], **extra}


def _folders(data_dir):  # noqa: F811
    with open(data_dir / "demo-drive.json", encoding="utf-8") as fh:
        return {f["name"]: f["parents"] for f in json.load(fh)["files"]}


def test_drive_files_stay_inside_the_scanned_folder(
        tools, tmp_path, data_dir, monkeypatch):  # noqa: F811
    out, args = _drive_plan(tools, tmp_path, data_dir, monkeypatch)
    with open(out["proposals_path"], encoding="utf-8") as fh:
        assert json.load(fh)["drive_root"] == "in"
    dry = json.loads(tools.organizer_execute(args))
    assert dry["inside"] == "scanned folder" and dry["steps"]
    ask = tools.approval_request("organizer_execute",
                                 {**args, "execute": True})
    assert "inside the folder they are in now (ID in)" in ask["message"]
    done = json.loads(tools.organizer_execute(
        {**args, "execute": True}, approved_in_pane=True))
    assert done["mode"] == "executed"
    assert _folders(data_dir)["Finance"] == ["in"]


def test_another_drive_folder_can_still_be_named(
        tools, tmp_path, data_dir, monkeypatch):  # noqa: F811
    _out, args = _drive_plan(tools, tmp_path, data_dir, monkeypatch,
                             root_folder_id="root")
    assert json.loads(tools.organizer_execute(args))["inside"] == "My Drive"
    json.loads(tools.organizer_execute(
        {**args, "execute": True}, approved_in_pane=True))
    assert _folders(data_dir)["Finance"] == ["root"]


def test_a_name_already_in_the_scanned_folders_own_target_is_seen(
        tools, tmp_path, data_dir, monkeypatch):  # noqa: F811
    _drive_plan(tools, tmp_path, data_dir, monkeypatch)
    path = str(data_dir / "demo-drive.json")
    with open(path, encoding="utf-8") as fh:
        files = json.load(fh)["files"]
    folder = "application/vnd.google-apps.folder"
    files += [
        {"id": "a", "name": "Finance", "mimeType": folder, "parents": ["in"]},
        {"id": "b", "name": "Crypto Transactions", "mimeType": folder,
         "parents": ["a"]},
        {"id": "c", "name": "2026", "mimeType": folder, "parents": ["b"]},
        {"id": "d", "name": "gold btc (1).png", "mimeType": "image/png",
         "parents": ["c"]}]
    workspace.write_json(path, {"files": files})
    out = _scan(tools, drive_folder_id="in")
    names = [r["proposed_filename"] for r in out["results"]]
    assert "gold btc (1)_2.png" in names


def test_an_older_proposals_file_keeps_going_to_my_drive(
        tools, tmp_path, data_dir, monkeypatch):  # noqa: F811
    out, args = _drive_plan(tools, tmp_path, data_dir, monkeypatch)
    for path in (args["proposals_path"], args["approvals_path"]):
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        del doc["drive_root"]
        workspace.write_json(path, doc)
    assert json.loads(tools.organizer_execute(args))["inside"] == "My Drive"


def test_a_yes_does_not_carry_to_another_place():
    entry = {"file_id": "f", "original_name": "a.png", "approved": False,
             "proposed_filename": "a.png", "target_folder_path": "/W/",
             "source_folder_ids": ["in"]}
    entry["proposal_hash"] = proposal_hash("f", "a.png", "/W/", "a.png", ["in"])
    doc = {**build_proposals([], drive_root="in"), "proposals": [entry]}
    yes = build_approvals(doc, ["f"], recorded_by="test")
    assert match_approvals(doc, yes) == ([entry], [])
    approved, problems = match_approvals({**doc, "drive_root": "other"}, yes)
    assert approved == [] and "different Drive folder" in problems[0]


def test_rebuilding_proposals_keeps_the_scanned_folder(
        tools, tmp_path, data_dir, monkeypatch):  # noqa: F811
    out, _args = _drive_plan(tools, tmp_path, data_dir, monkeypatch)
    again = json.loads(tools.organizer_propose({
        "scan_report": out["report_path"], "proposals_path": "again.json"}))
    with open(again["proposals_path"], encoding="utf-8") as fh:
        assert json.load(fh)["drive_root"] == "in"
