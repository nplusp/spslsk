"""Diagnostic — runs the real search pipeline against the live slskd and
reports what happens at each stage for a set of troubled tracks.

Not a pytest test — a standalone script. Run with:
    .venv/bin/python tests/diagnose_search.py

Requires the docker stack to be up (slskd reachable on localhost:5030).
"""
import asyncio
import os
import sys
from pathlib import Path

# Ensure project root is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Load .env so the real SLSKD_API_KEY reaches SlskdClient
from dotenv import load_dotenv
load_dotenv()

# Talk to slskd on the host, not inside the docker network
os.environ["SLSKD_URL"] = "http://localhost:5030"

from app.slskd_client import SlskdClient
from app.downloader import (
    _build_search_queries,
    _clean_query,
    _matches_track,
    _score_file,
    _get_file_extension,
    _describe_quality,
    AUDIO_EXTENSIONS,
)


TROUBLED = [
    ("Peaches, Paula Temple", "Rub - Paula Temple Remix"),
]


async def diagnose(client: SlskdClient, artist: str, title: str) -> None:
    print(f"\n{'=' * 72}")
    print(f"TRACK: {artist} — {title}")
    print("=" * 72)

    cleaned_artist = _clean_query(artist)
    cleaned_title = _clean_query(title)
    print(f"After _clean_query:")
    print(f"  artist: '{artist}'  ->  '{cleaned_artist}'")
    print(f"  title:  '{title}'  ->  '{cleaned_title}'")

    queries = _build_search_queries(artist, title)
    print(f"\nQueries that will be sent to slskd (in order):")
    for i, q in enumerate(queries, 1):
        print(f"  {i}. '{q}'")

    total_responses = 0
    total_files = 0
    accepted_after_match = 0
    accepted_after_audio = 0
    best_candidates = []

    for q_idx, query in enumerate(queries, 1):
        print(f"\n--- Running query {q_idx}: '{query}' ---")
        try:
            search_id = await client.search(query)
            responses = await client.wait_for_search(search_id, timeout=20, poll_interval=4)
            await client.delete_search(search_id)
        except Exception as e:
            print(f"  ERROR: {e}")
            continue

        resp_count = len(responses)
        file_count = sum(len(r.get("files", [])) for r in responses)
        print(f"  slskd returned {resp_count} responses containing {file_count} files")
        total_responses += resp_count
        total_files += file_count

        # Walk through the filter pipeline like _search_and_download_track does
        stage_audio = 0
        stage_matched = 0
        for resp in responses:
            for f in resp.get("files", []):
                fname = f.get("filename", "")
                ext = _get_file_extension(fname)
                if ext not in AUDIO_EXTENSIONS:
                    continue
                stage_audio += 1
                if _matches_track(fname, artist, title):
                    stage_matched += 1
                    best_candidates.append({
                        "username": resp.get("username", ""),
                        "file": f,
                        "filename_tail": fname.split("\\")[-1][:80],
                    })

        print(f"  After audio-extension filter:  {stage_audio}")
        print(f"  After _matches_track filter:   {stage_matched}")
        accepted_after_audio += stage_audio
        accepted_after_match += stage_matched

        if stage_matched > 0:
            print(f"  -> Stopping on first non-empty result (matches production logic)")
            print(f"  Matched candidates (up to 10):")
            for c in best_candidates[:10]:
                print(f"    [{c['username']}] {c['filename_tail']}")
            break
        else:
            # Show 3 sample filenames that slskd returned but we rejected
            samples = []
            for resp in responses:
                for f in resp.get("files", []):
                    samples.append(f.get("filename", "").split("\\")[-1])
                    if len(samples) >= 3:
                        break
                if len(samples) >= 3:
                    break
            if samples:
                print(f"  Sample rejected filenames:")
                for s in samples:
                    print(f"    - {s[:90]}")

    # Final summary
    print(f"\n--- SUMMARY ---")
    print(f"  Total slskd responses across queries: {total_responses}")
    print(f"  Total files returned:                 {total_files}")
    print(f"  Audio files (after ext filter):       {accepted_after_audio}")
    print(f"  Accepted (after _matches_track):      {accepted_after_match}")

    if not best_candidates:
        print(f"  RESULT: NOT FOUND -> production code returns 'not_found'")
    else:
        best = sorted(best_candidates, key=lambda c: _score_file(c["file"]))[0]
        print(f"  RESULT: Would download -> {best['filename_tail']}")
        print(f"  Quality: {_describe_quality(best['file'])}")


async def main() -> None:
    client = SlskdClient()
    ok = await client.health_check()
    print(f"slskd health: {ok}")
    if not ok:
        print("slskd not reachable / not logged in — aborting")
        return

    for artist, title in TROUBLED:
        await diagnose(client, artist, title)


if __name__ == "__main__":
    asyncio.run(main())
