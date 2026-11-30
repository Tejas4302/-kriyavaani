"""Local, read-only browser voice prototype. Do not expose publicly."""
import asyncio
import json
import os
from pathlib import Path
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from google import genai
from google.genai import types
from main import asset_context
from workspace import router, identity, draft_escalation, save_escalation
from uuid import uuid4

app = FastAPI(title="KriyaVaani Voice")
app.include_router(router)
tool = types.Tool(function_declarations=[types.FunctionDeclaration(
    name="get_asset_context", description="Get current synthetic industrial asset telemetry, history, SOP and inventory.",
    parameters=types.Schema(type=types.Type.OBJECT, properties={"asset_id":types.Schema(type=types.Type.STRING)}, required=["asset_id"])
), types.FunctionDeclaration(name="propose_escalation", description="Draft an incident escalation for operator review, never submit it yourself.", parameters=types.Schema(type=types.Type.OBJECT, properties={"asset_id":types.Schema(type=types.Type.STRING),"category":types.Schema(type=types.Type.STRING,enum=["maintenance","quality","safety","production","inventory"]),"summary":types.Schema(type=types.Type.STRING)},required=["asset_id","category","summary"]))])

@app.get("/")
def index():
    return FileResponse(Path(__file__).parent / "voice.html")

@app.websocket("/voice")
async def voice(ws: WebSocket):
    origin = ws.headers.get("origin", "")
    host = ws.headers.get("host", "")
    allowed = {"https://" + host, "http://" + host}
    preview_host = os.getenv("WEB_HOST", "")
    if preview_host:
        allowed.add("https://" + os.getenv("PORT", "8080") + "-" + preview_host)
    explicit = os.getenv("KRIYAVAANI_ALLOWED_ORIGIN", "").strip().rstrip("/")
    if explicit:
        allowed.add(explicit)
    if origin not in allowed:
        import logging
        logging.warning("WebSocket origin rejected: origin=%r host=%r", origin, host)
        await ws.close(code=1008)
        return
    await ws.accept()
    try:
        auth = await asyncio.wait_for(ws.receive_json(), timeout=15)
        user = await asyncio.to_thread(identity, auth.get("token",""))
    except Exception:
        await ws.close(code=1008)
        return
    language = auth.get("language", "auto")
    languages = {"ta":"Tamil (தமிழ்)", "kn":"Kannada (ಕನ್ನಡ)", "hi":"Hindi (हिन्दी)", "en":"English"}
    if language not in {*languages, "auto"}:
        await ws.close(code=1008)
        return
    language_rule = ("Initial language preference: " + languages[language] + ". This is only a starting hint, not a permanent restriction. " if language != "auto" else "") + "On EVERY user turn, identify the language of the latest spoken utterance independently of previous turns. Respond in that language even if the preceding conversation was in a different language. An explicit request to switch languages overrides previous preferences. Do not translate the user into Kannada. Retain the asset, incident and tool context across language switches. If uncertain, ask which language the user prefers. "
    pending = {}
    client = genai.Client(vertexai=True, project=os.getenv("GOOGLE_CLOUD_PROJECT","kriyavaani-ai"),
        location=os.getenv("GOOGLE_CLOUD_LOCATION","us-central1"),
        http_options=types.HttpOptions(api_version="v1beta1"))
    config = types.LiveConnectConfig(response_modalities=["AUDIO"],
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(), tools=[tool],
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Kore"))),
        system_instruction="You are KriyaVaani, an industrial incident reporting assistant. " + language_rule + " Preserve code switching and technical identifiers. Tamil and Kannada are distinct languages; never substitute one for the other. Always query get_asset_context for asset questions. Never invent records or diagnose current faults from past history. Escalate to qualified staff. For explicit requests to report or escalate an issue, call propose_escalation to draft it. Explain the operator must confirm using the displayed button. Never claim an escalation was submitted before confirmation. Never claim to create work orders or control equipment. Keep replies short.")
    try:
        async with client.aio.live.connect(model=os.getenv("GEMINI_LIVE_MODEL","gemini-3.8-live"),config=config) as session:
            await ws.send_json({"type":"ready"})
            async def upstream():
                while True:
                    data = await ws.receive()
                    if data["type"] == "websocket.disconnect":
                        return
                    if data.get("bytes"):
                        if len(data["bytes"]) > 64000:
                            raise ValueError("Audio frame too large")
                        await session.send_realtime_input(audio=types.Blob(data=data["bytes"],mime_type="audio/pcm;rate=16000"))
                    elif data.get("text", "").startswith("language:"):
                        requested = data["text"][9:]
                        if requested not in {*languages, "auto"}:
                            continue
                        instruction = ("For the next response use " + languages[requested] + ". Keep all prior incident context. Follow the language of subsequent spoken turns." if requested != "auto" else "Resume automatic language detection on every spoken turn. Keep all prior incident context.")
                        await session.send_realtime_input(text=instruction + " Briefly acknowledge the language preference without taking any incident action.")
                        await ws.send_json({"type":"language","language":requested})
                    elif data.get("text", "").startswith("confirm:"):
                        key = data["text"][8:]
                        if key in pending:
                            result = await asyncio.to_thread(save_escalation, key, pending[key], user)
                            pending.pop(key, None)
                            await ws.send_json({"type":"submitted","data":result})
                    elif data.get("text") == "end":
                        await session.send_realtime_input(audio_stream_end=True)
            async def downstream():
                while True:
                    async for msg in session.receive():
                        if msg.tool_call:
                            responses=[]
                            for call in msg.tool_call.function_calls:
                                try:
                                    if call.name == "get_asset_context":
                                        result=await asyncio.to_thread(asset_context, call.args["asset_id"])
                                        result=json.loads(json.dumps(result,default=str))
                                    elif call.name == "propose_escalation":
                                        draft=await asyncio.to_thread(draft_escalation, **call.args)
                                        key=uuid4().hex
                                        pending.clear()
                                        pending[key]=draft
                                        await ws.send_json({"type":"draft","data":dict(draft,id=key)})
                                        result={"status":"awaiting_operator_confirmation","poc":draft["poc"]}
                                    else:
                                        raise ValueError("Unknown tool")
                                except Exception:
                                    result={"error":"Asset context unavailable; ask for asset ID or retry."}
                                responses.append(types.FunctionResponse(id=call.id,name=call.name,response={"result":result}))
                            await session.send_tool_response(function_responses=responses)
                        c=msg.server_content
                        if c:
                            if c.interrupted:
                                await ws.send_json({"type":"interrupt"})
                            if c.input_transcription:
                                await ws.send_json({"type":"user","text":c.input_transcription.text or ""})
                            if c.output_transcription:
                                await ws.send_json({"type":"assistant","text":c.output_transcription.text or ""})
                        if msg.data:
                            await ws.send_bytes(msg.data)
                        if c and c.turn_complete:
                            await ws.send_json({"type":"turn_complete"})
            tasks=[asyncio.create_task(upstream()),asyncio.create_task(downstream())]
            try:
                done,_=await asyncio.wait(tasks,timeout=300,return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks,return_exceptions=True)
    except WebSocketDisconnect:
        pass
    except Exception:
        import logging
        logging.exception("Voice session failed")
        try:
            await ws.send_json({"type":"error","text":"Voice session failed; inspect server terminal."})
        except Exception:
            pass
    finally:
        try:
            await ws.close()
        except Exception:
            pass
