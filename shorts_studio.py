"""
Shorts Studio - AI YouTube Shorts automation with a mandatory approval step.

Install:  pip install streamlit anthropic edge-tts requests pillow numpy google-api-python-client google-auth-oauthlib
Also install FFmpeg (with libass) and put NotoSansTamil-Bold.ttf in ./fonts
Env vars: ANTHROPIC_API_KEY, PEXELS_API_KEY   (YouTube: client_secret.json, optional)
Run:      streamlit run shorts_studio.py
"""
import os, re, json, time, wave, random, asyncio, shutil, textwrap, subprocess
from pathlib import Path
import numpy as np, requests, streamlit as st, edge_tts, anthropic
from PIL import Image, ImageDraw, ImageFont, ImageEnhance

W, H, SR = 1080, 1920, 44100
MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")
VOICE = os.getenv("TTS_VOICE", "ta-IN-PallaviNeural")  # or ta-IN-ValluvarNeural
FONT = os.getenv("TAMIL_FONT", "fonts/NotoSansTamil-Bold.ttf")
OUT, CACHE, HIST = Path("output"), Path("cache"), Path("history.json")
CACHE.mkdir(exist_ok=True)

SYSTEM = """You are a senior YouTube Shorts writer for a Tamil audience. Return ONLY JSON:
{"title": "<=70 chars, curiosity-driven", "description": "2-3 lines + call to action",
 "hashtags": ["#Shorts", ...5-8], "tags": [10-15 keywords], "thumbnail_text": "<=4 punchy words",
 "fact_check_notes": "claims the creator should verify",
 "scenes": [{"part": "hook|problem|main|surprise", "narration": "...", "keywords": "2-3 English words for stock footage"}]}
Rules: exactly 6 scenes in order: hook, problem, main, main, main, surprise.
Hook = shocking first 3 seconds (max 8 words). Problem builds curiosity. Main delivers real, accurate value.
Surprise = twist or conclusion plus a reason to follow. Total narration 60-70 words (~30 seconds).
Narration: natural spoken Tamil in Tamil script, mixing common English words in Latin letters
(like everyday Tanglish). Short punchy sentences, no filler. Original ideas, factually accurate, no copied text."""


def llm(prompt):
    r = anthropic.Anthropic().messages.create(
        model=MODEL, max_tokens=3000, system=SYSTEM,
        messages=[{"role": "user", "content": prompt}])
    return json.loads(re.search(r"\{.*\}", r.content[0].text, re.S).group(0))


def ff(*a, cwd):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *map(str, a)], cwd=cwd, check=True)


def dur(p):
    o = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(p)], capture_output=True, text=True, check=True)
    return float(o.stdout.strip())


# ---------- voice (swap this function for ElevenLabs etc. if you want) ----------
def tts(text, path):
    asyncio.run(edge_tts.Communicate(text, VOICE, rate="+6%").save(str(path)))


# ---------- visuals: Pexels (free licence, commercial use OK, no attribution needed) ----------
def stock(kw, n=5):
    h = {"Authorization": os.environ["PEXELS_API_KEY"]}
    for q in (kw, "abstract background"):
        r = requests.get("https://api.pexels.com/videos/search", headers=h, timeout=30,
                         params={"query": q, "orientation": "portrait", "per_page": n}).json()
        if r.get("videos"):
            break
    out = []
    for v in r["videos"]:
        f = min(v["video_files"], key=lambda x: abs(x["height"] - 1920))
        p = CACHE / f"{v['id']}.mp4"
        if not p.exists():
            p.write_bytes(requests.get(f["link"], timeout=120).content)
        out.append((p.resolve(), v["duration"]))
    return out


# ---------- captions (ASS: word-by-word highlight + pop animation) ----------
def ts(t):
    return f"{int(t//3600)}:{int(t%3600//60):02d}:{t%60:05.2f}"


def make_ass(scenes, durs, path):
    hdr = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Default,Noto Sans Tamil,78,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,7,2,2,60,60,520,1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""
    lines, t0 = [], 0.0
    for sc, d in zip(scenes, durs):
        words = sc["narration"].split()
        wt = [len(w) + 2 for w in words]
        edges, acc = [], 0
        for x in wt:
            edges.append(t0 + d * acc / sum(wt)); acc += x
        edges.append(t0 + d)
        for c in range(0, len(words), 3):
            chunk = words[c:c + 3]
            for i, _ in enumerate(chunk):
                txt = " ".join(
                    ("{\\c&H00E5FF&\\fscx100\\fscy100\\t(0,90,\\fscx118\\fscy118)}" + w + "{\\r}") if k == i else w
                    for k, w in enumerate(chunk))
                lines.append(f"Dialogue: 0,{ts(edges[c+i])},{ts(edges[c+i+1])},Default,,0,0,0,,{txt}")
        t0 += d
    Path(path).write_text(hdr + "\n".join(lines), encoding="utf-8")


# ---------- original music + SFX (synthesised = 100% copyright-safe) ----------
def wavwrite(path, x):
    x = (np.clip(x, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes(np.column_stack([x, x]).tobytes())


def make_bed(total, cuts, impacts, path):
    n = int((total + 1) * SR); t = np.arange(n) / SR
    chords = [(220, 261.63, 329.63), (174.61, 220, 261.63), (261.63, 329.63, 392), (196, 246.94, 293.66)]
    music, bar = np.zeros(n), 2.4
    for i in range(int(total // bar) + 2):
        s, e = int(i * bar * SR), int((i + 1) * bar * SR)
        if s >= n: break
        seg = t[s:e] - t[s]
        env = np.clip(seg / 0.4, 0, 1) * np.clip((bar - seg) / 0.4, 0, 1)
        for f in chords[i % 4]:
            music[s:e] += (np.sin(2*np.pi*f*seg) + 0.3*np.sin(4*np.pi*f*seg)) * env / 6
    for b in np.arange(0, total, 0.6):  # soft kick pulse
        s = int(b * SR); x = np.arange(min(int(0.3 * SR), n - s)) / SR
        music[s:s+len(x)] += np.sin(2*np.pi*55*x) * np.exp(-x*12) * 0.5
    music = music / np.abs(music).max() * 0.35
    sfx = np.zeros(n)
    for c in cuts:  # whoosh on every cut
        m = int(0.3 * SR); s = int(max(c - 0.2, 0) * SR)
        w = np.convolve(np.random.randn(m), np.ones(6) / 6, "same") * np.hanning(m) * 0.35
        sfx[s:s+m] += w[:max(0, min(m, n - s))]
    for c in impacts:  # bass impact
        s = int(c * SR); x = np.arange(min(int(0.8 * SR), n - s)) / SR
        sfx[s:s+len(x)] += np.sin(2*np.pi*48*x) * np.exp(-x*5) * 0.7
    wavwrite(path, music + sfx)


# ---------- thumbnail ----------
def make_thumb(d, text):
    ff("-ss", 1.2, "-i", "video.mp4", "-frames:v", 1, "frame.png", cwd=d)
    im = ImageEnhance.Brightness(Image.open(d / "frame.png").convert("RGB")).enhance(0.6)
    dr = ImageDraw.Draw(im)
    try: f = ImageFont.truetype(FONT, 170)
    except OSError: f = ImageFont.load_default(120)
    lines = textwrap.wrap(text, 11) or [text]
    y = 650
    for ln in lines:
        b = dr.textbbox((0, 0), ln, font=f, stroke_width=10)
        dr.text(((W - (b[2]-b[0])) / 2, y), ln, font=f, fill=(255, 229, 0), stroke_width=10, stroke_fill="black")
        y += (b[3] - b[1]) + 50
    im.save(d / "thumbnail.jpg", quality=92)


# ---------- the whole build ----------
def build(script, d):
    d.mkdir(parents=True, exist_ok=True)
    if Path("fonts").exists() and not (d / "fonts").exists():
        shutil.copytree("fonts", d / "fonts")
    sc = script["scenes"]
    raws = []
    for i, s in enumerate(sc):
        tts(s["narration"], d / f"v{i}.mp3"); raws.append(d / f"v{i}.mp3")
    f = min(1.3, sum(dur(r) for r in raws) / 29.5)  # speed up slightly if over 30s
    af = f"atempo={f:.3f}" if f > 1.03 else "anull"
    for i in range(len(sc)):
        ff("-i", f"v{i}.mp3", "-af", af, "-ar", SR, "-ac", 2, f"v{i}.wav", cwd=d)
    durs = [dur(d / f"v{i}.wav") for i in range(len(sc))]
    with open(d / "vl.txt", "w") as fh:
        fh.writelines(f"file 'v{i}.wav'\n" for i in range(len(sc)))
    ff("-f", "concat", "-safe", 0, "-i", "vl.txt", "-c", "copy", "voice.wav", cwd=d)

    clips, cuts, k, t = [], [], 0, 0.0  # fast cuts (~2.4s) + alternating punch-in zoom
    for s, sd in zip(sc, durs):
        pool = stock(s["keywords"])
        n = max(1, round(sd / 2.4))
        for j in range(n):
            src, vd = pool[(len(clips) + j) % len(pool)]
            ln = sd / n; z = 1.0 if k % 2 == 0 else 1.15
            ff("-ss", round(random.uniform(0, max(0, vd - ln - 0.2)), 2), "-i", src,
               "-vf", f"scale={int(W*z)}:{int(H*z)}:force_original_aspect_ratio=increase,crop={W}:{H},fps=30,setsar=1,tpad=stop_mode=clone:stop_duration=5",
               "-t", round(ln, 3), "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", 20,
               "-pix_fmt", "yuv420p", f"c{k}.mp4", cwd=d)
            clips.append(f"c{k}.mp4"); k += 1; t += ln; cuts.append(t)
        # (cut time is end of each subclip)
    with open(d / "cl.txt", "w") as fh:
        fh.writelines(f"file '{c}'\n" for c in clips)
    ff("-f", "concat", "-safe", 0, "-i", "cl.txt", "-c", "copy", "video.mp4", cwd=d)

    total = sum(durs)
    make_ass(sc, durs, d / "captions.ass")
    make_bed(total, cuts[:-1], [0, total - durs[-1]], d / "bed.wav")
    ff("-i", "video.mp4", "-i", "voice.wav", "-i", "bed.wav", "-filter_complex",
       "[0:v]ass=captions.ass:fontsdir=fonts[v];[1:a]asplit=2[v1][v2];"
       "[2:a][v1]sidechaincompress=threshold=0.04:ratio=10:attack=20:release=300[bed];"
       "[v2][bed]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-14[a]",
       "-map", "[v]", "-map", "[a]", "-t", round(total, 2), "-c:v", "libx264", "-crf", 19,
       "-preset", "medium", "-c:a", "aac", "-b:a", "192k", "-pix_fmt", "yuv420p", "final.mp4", cwd=d)
    make_thumb(d, script["thumbnail_text"])
    meta = f"{script['title']}\n\n{script['description']}\n\n{' '.join(script['hashtags'])}\n\nTags: {', '.join(script['tags'])}"
    (d / "metadata.txt").write_text(meta, encoding="utf-8")
    return total


# ---------- YouTube upload (only ever called after approval + confirmation) ----------
def publish(d, script, privacy):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build as yt_build
    from googleapiclient.http import MediaFileUpload
    sc, tok, creds = ["https://www.googleapis.com/auth/youtube.upload"], Path("token.json"), None
    if tok.exists(): creds = Credentials.from_authorized_user_file(tok, sc)
    if creds and creds.expired and creds.refresh_token: creds.refresh(Request())
    if not creds or not creds.valid:
        creds = InstalledAppFlow.from_client_secrets_file("client_secret.json", sc).run_local_server(port=0)
    tok.write_text(creds.to_json())
    yt = yt_build("youtube", "v3", credentials=creds)
    desc = script["description"] + "\n\n" + " ".join(script["hashtags"]) + "\n\nCreated with AI assistance."
    body = {"snippet": {"title": script["title"][:100], "description": desc, "tags": script["tags"], "categoryId": "22"},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True}}
    r = yt.videos().insert(part="snippet,status", body=body,
                           media_body=MediaFileUpload(str(d / "final.mp4"), resumable=True)).execute()
    try: yt.thumbnails().set(videoId=r["id"], media_body=MediaFileUpload(str(d / "thumbnail.jpg"))).execute()
    except Exception: pass
    return f"https://youtube.com/shorts/{r['id']}"


# ================= UI =================
st.set_page_config(page_title="Shorts Studio", page_icon="🎬", layout="centered")
st.title("🎬 Shorts Studio")
s = st.session_state


def run(topic=None, feedback=None):
    hist = json.loads(HIST.read_text()) if HIST.exists() else []
    with st.status("Working... (writing, voicing, editing)", expanded=True) as stt:
        if feedback:
            st.write("Revising script from your feedback...")
            s.script = llm(f"Current script JSON:\n{json.dumps(s.script, ensure_ascii=False)}\n\n"
                           f"Creator feedback: {feedback}\nRevise accordingly. Same schema and 30s structure.")
        else:
            st.write("Writing a fresh viral script...")
            s.script = llm(f"Topic/niche: {topic or 'you choose a fresh viral idea'}\nAvoid past titles: {hist[-30:]}")
        s.dir = OUT / time.strftime("%Y%m%d_%H%M%S")
        st.write("Voiceover, footage, captions, music, edit...")
        s.total = build(s.script, s.dir)
        HIST.write_text(json.dumps(hist + [s.script["title"]], ensure_ascii=False))
        s.approved = False
        stt.update(label="Ready for your review", state="complete")


topic = st.text_input("Niche or topic (leave blank and AI picks one)")
if st.button("✨ Create video", type="primary"):
    run(topic=topic)

if "dir" in s:
    d, sc = s.dir, s.script
    st.divider()
    st.video(str(d / "final.mp4"))
    st.caption(f"Length: {s.total:.1f}s  |  1080x1920")
    st.image(str(d / "thumbnail.jpg"), width=220)
    st.subheader(sc["title"])
    st.write(sc["description"]); st.write(" ".join(sc["hashtags"]))
    with st.expander("Script"):
        for x in sc["scenes"]:
            st.markdown(f"**{x['part'].title()}**: {x['narration']}")
    st.warning("Verify before publishing: " + sc.get("fact_check_notes", "-"))

    if not s.get("approved"):
        fb = st.text_area("Want changes? Describe them (e.g. 'stronger hook, funnier ending')")
        c1, c2 = st.columns(2)
        if c1.button("🔁 Apply changes", disabled=not fb):
            run(feedback=fb); st.rerun()
        if c2.button("✅ Approve"):
            s.approved = True; st.rerun()
    else:
        st.success("Approved. Download or publish below.")
        st.download_button("⬇️ Download video", (d / "final.mp4").read_bytes(), "short.mp4")
        st.download_button("⬇️ Download thumbnail", (d / "thumbnail.jpg").read_bytes(), "thumbnail.jpg")
        st.download_button("⬇️ Download title/description/tags", (d / "metadata.txt").read_bytes(), "metadata.txt")
        st.markdown("**Publish to YouTube** (optional)")
        priv = st.selectbox("Visibility", ["private", "unlisted", "public"])
        ok = st.checkbox("I confirm: upload this video to my channel now")
        if st.button("🚀 Publish", disabled=not ok):
            st.success(publish(d, sc, priv))
        if st.button("↩️ Un-approve / edit more"):
            s.approved = False; st.rerun()
