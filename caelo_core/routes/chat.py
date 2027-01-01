"""WebSocket czatu ze streamingiem (SSE -> WS) — na **Responses API** (M10).

Protokół (JSON tekstowe ramki):
  klient -> serwer:
    {"type":"chat","messages":[...],"provider":"xai|google|openai","model":"...","temperature":0.7,
     "system_prompt":"...","search_mode":"auto|on|off","sources":["web","x"]}
    {"type":"stop"}                      # przerwij bieżące generowanie
  serwer -> klient:
    {"type":"delta","delta":"<przyrost treści>"}   # przyrostowo — klient skleja
    {"type":"tool_call","tool":"web_search|x_search","status":"...","query":"..."}
    {"type":"citations","citations":[{"url","title"}, ...]}   # źródła live-searcha
    {"type":"usage","usage":{...},"tool_calls":<n>}           # koszt (BYO-key, B6)
    {"type":"artifact","artifact":{"id","kind","mime"}}       # M20: medium utworzone w czacie
    {"type":"done","full":"<pełna odpowiedź>"}
    {"type":"error","error":"..."}

Rdzeń czatu idzie przez **`responses_client.stream_response`** (M10-B1): jeden
nowoczesny kanał gotowy na narzędzia serwerowe (live search — B2) i wizję (B3).
Stare `chat/completions` zostaje TYLKO jako fallback dla czystego czatu (bez
narzędzi), gdy Responses zawiedzie przed pierwszą deltą — `search_parameters` jest
i tak wycofane (410 Gone). Most streamingu jak dotąd: blokujące wywołanie biegnie
w wątku, delty/zdarzenia trafiają do `WsStream` (ograniczona kolejka + backpressure,
P1-3/P0-9), a {"type":"stop"} ustawia per-request stop_flag w trakcie streamu.
UTF-8 zachowane jawnie (responses_client + APIManager).

Autoryzacja: token w query (`?token=...`) — przeglądarkowy WebSocket nie pozwala
ustawić nagłówka Authorization.
"""

from __future__ import annotations

import json
import logging
import threading

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

import config  # type: ignore

from caelo_core import chat_media_tools, responses_client
from caelo_core import validation as V
from caelo_core.errors import masked_error
from caelo_core.models.registry import get_model_registry
from caelo_core.providers.errors import ProviderError
from caelo_core.providers.ids import ACTIVE_CHAT_PROVIDER_IDS, normalize_provider_id
from caelo_core.routes._ws import WsStream
from caelo_core.state import ws_authorized

log = logging.getLogger(__name__)

router = APIRouter()


def _has_rich_input(messages) -> bool:
    """True, jeśli którakolwiek wiadomość niesie obraz (`image_url`) lub dokument
    (`document`) — oba wymagają rodziny grok-4 (wizja M10-B3 / dokument M10-B4)."""
    for m in messages or []:
        content = m.get("content") if isinstance(m, dict) else None
        if isinstance(content, list):
            for p in content:
                if isinstance(p, dict) and p.get("type") in ("image_url", "document"):
                    return True
    return False


def _is_grok4(model: str) -> bool:
    """Rodziny grok-4 i grok-5 (wizja + dokumenty wymagają ich — M10-B3/B4).
    grok-3 i grok-build-0.1 są text-only z perspektywy wizji/dokumentów."""
    m = (model or "").lower()
    return m.startswith("grok-4") or m.startswith("grok-5")


def _last_user_text(messages) -> str:
    """Ostatnia wiadomość użytkownika jako czysty tekst (string albo części
    multimodalne content[]). Do zindeksowania promptu w historii huba (M9-B2)."""
    for m in reversed(messages or []):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        content = m.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return " ".join(
                p.get("text", "") for p in content
                if isinstance(p, dict) and p.get("type") == "text" and p.get("text")
            )
        return ""
    return ""


@router.websocket("/chat/stream")
async def chat_stream(ws: WebSocket) -> None:
    if not ws_authorized(ws):  # P0-8: fail-closed token + Origin
        await ws.close(code=1008)  # policy violation (przed accept -> odmowa handshake)
        return

    await ws.accept()
    backend = getattr(ws.app.state, "backend", None)
    if backend is None:
        await ws.send_json({"type": "error", "error": "Backend not initialized"})
        await ws.close()
        return

    current: dict = {"thread": None, "stop": None}  # P1-3: single-flight worker

    async with WsStream(ws) as stream:

        def start_google_worker(messages, model: str, temperature: float,
                                reasoning_effort=None) -> None:
            """Gemini/Vertex: neutralny streaming tekstu, obrazów i PDF.

            Narzędzia xAI (X Search, remote MCP i media function-calling) nie są
            przenoszone do Gemini. Renderer ukrywa odpowiadające im kontrolki.
            """
            stop = threading.Event()
            current["stop"] = stop

            def on_delta(delta: str, _full: str) -> None:
                if not stream.emit({"type": "delta", "delta": delta}):
                    stop.set()

            def on_tool(ev: dict) -> None:
                if not stream.emit({"type": "tool_call", **ev}):
                    stop.set()

            def worker() -> None:
                try:
                    result = backend.get_provider("google").stream_chat(
                        messages,
                        model=model,
                        temperature=temperature,
                        reasoning_effort=reasoning_effort,
                        search_grounding=False,
                        on_delta=on_delta,
                        on_tool=on_tool,
                        stop_flag=stop.is_set,
                    )
                    full = result.text
                    if result.citations:
                        stream.emit({"type": "citations", "citations": list(result.citations)})
                    if result.usage or result.tool_calls:
                        stream.emit({"type": "usage", "usage": result.usage,
                                     "tool_calls": result.tool_calls})
                    stream.emit({"type": "done", "full": full})
                    prompt = _last_user_text(messages)
                    if full or prompt:
                        backend.record_event(
                            mode="chat", text=full or "",
                            meta={"prompt": prompt, "provider": "google", "model": model,
                                  "search_mode": "off", "tool_calls": result.tool_calls,
                                  "usage": result.usage,
                                  "citations": [c.get("url") for c in result.citations]},
                        )
                except Exception as exc:  # noqa: BLE001
                    # ProviderError jest już znormalizowany i pozbawiony sekretów;
                    # ValueError pochodzi z walidacji lokalnego formatu załącznika.
                    # Oba komunikaty są celowo użyteczne dla użytkownika.
                    public = str(exc) if isinstance(exc, (ProviderError, ValueError)) else masked_error(
                        exc, "Chat request failed"
                    )
                    stream.emit({"type": "error", "error": public})

            t = threading.Thread(target=worker, daemon=True)
            current["thread"] = t
            stream.track(t)
            t.start()

        def start_openai_worker(messages, model: str, search_mode: str,
                                reasoning_effort=None) -> None:
            """OpenAI Responses: stateless, ``store:false`` i opcjonalny web search."""
            stop = threading.Event()
            current["stop"] = stop

            def on_delta(delta: str, _full: str) -> None:
                if not stream.emit({"type": "delta", "delta": delta}):
                    stop.set()

            def on_tool(ev: dict) -> None:
                if not stream.emit({"type": "tool_call", **ev}):
                    stop.set()

            def worker() -> None:
                try:
                    result = backend.get_provider("openai").stream_chat(
                        messages,
                        model=model,
                        temperature=0.7,  # adapter OpenAI celowo pomija temperature
                        reasoning_effort=reasoning_effort,
                        search_mode=search_mode,
                        on_delta=on_delta,
                        on_tool=on_tool,
                        stop_flag=stop.is_set,
                    )
                    full = result.text
                    if result.citations:
                        stream.emit({"type": "citations", "citations": list(result.citations)})
                    if result.usage or result.tool_calls:
                        stream.emit({"type": "usage", "usage": result.usage,
                                     "tool_calls": result.tool_calls})
                    stream.emit({"type": "done", "full": full})
                    prompt = _last_user_text(messages)
                    if full or prompt:
                        backend.record_event(
                            mode="chat", text=full or "",
                            meta={"prompt": prompt, "provider": "openai", "model": model,
                                  "search_mode": search_mode,
                                  "tool_calls": result.tool_calls,
                                  "usage": result.usage,
                                  "citations": [c.get("url") for c in result.citations]},
                        )
                except Exception as exc:  # noqa: BLE001
                    public = str(exc) if isinstance(exc, (ProviderError, ValueError)) else masked_error(
                        exc, "OpenAI chat request failed"
                    )
                    stream.emit({"type": "error", "error": public})

            t = threading.Thread(target=worker, daemon=True)
            current["thread"] = t
            stream.track(t)
            t.start()

        def start_worker(messages, model: str, temperature: float,
                         search_mode: str, sources, reasoning_effort=None) -> None:
            stop = threading.Event()        # P1-3: stop_event PER-REQUEST
            current["stop"] = stop
            got = {"any": False}
            # M10-B5: wiedza projektu NIE idzie przez serwerowy file_search (xAI go nie
            # ma — 404). Dokumenty projektu user dołącza do wiadomości na żądanie
            # („Attach all"), więc trafiają tu już jako bloki `document` w `messages`.
            tools = responses_client.build_search_tools(search_mode, sources)
            # M14-B2: narzędzia MCP (lokalne) jako function-calling + (B3) native remote
            # MCP. Czat NIE ma interaktywnego modala zatwierdzeń (to ma agent — F2), więc
            # polityka czatu: READONLY działa; MUTUJĄCE tylko gdy WCZEŚNIEJ dopuszczone na
            # współdzielonej allowliście („Always allow" z agenta), inaczej odmowa z
            # czytelnym komunikatem. Dane lokalne nie wychodzą poza sidecar.
            mcp_fn_tools = backend.mcp.tool_defs_for_responses()
            remote_tools = backend.mcp.remote_tool_blocks()
            # M20: narzędzia generowania mediów (obraz/wideo) jako function-calling czatu —
            # Grok robi to natywnie, ale Responses API nie ma serwerowego image-gen.
            media_tools = list(chat_media_tools.MEDIA_TOOL_DEFS) if config.CHAT_MEDIA_TOOLS else []
            fn_tools = (mcp_fn_tools or []) + media_tools
            # Fallback na legacy dotyczy CZYSTEGO czatu (search/MCP/remote nie istnieją w
            # legacy chat/completions). Narzędzia mediów są AMBIENTNE (zawsze dołączone) i
            # NIE blokują fallbacku — plain Q&A może spaść na legacy mimo ich dostępności.
            has_tools = bool(tools or mcp_fn_tools or remote_tools)

            def mcp_tool_handler(name: str, args: dict) -> str:
                mgr = backend.mcp
                if not mgr.is_mcp_tool(name):
                    return f"Error: unknown tool {name}"
                if mgr.is_mutating(name) and backend.permissions.needs_approval_key(f"mcp:{name}"):
                    return (f"Error: '{name}' changes state and is not approved for chat. "
                            "Approve it in the Code agent (\"Always allow\") or MCP settings, then retry.")
                try:
                    return mgr.call_tool(name, args)
                except Exception as exc:  # noqa: BLE001
                    return f"Error: MCP tool failed: {exc}"

            def on_delta(delta: str, _full: str) -> None:
                got["any"] = True
                # P1-3: wysyłaj PRZYROST (delta), nie skumulowane full (było O(n²) pasma).
                if not stream.emit({"type": "delta", "delta": delta}):
                    stop.set()  # konsument zniknął → przerwij streaming z xAI

            def on_tool(ev: dict) -> None:
                # M10-F1: aktywność narzędzia serwerowego (live search) → wskaźnik UI.
                if not stream.emit({"type": "tool_call", **ev}):
                    stop.set()

            def emit_artifact(art: dict) -> None:
                # M20: artefakt wygenerowany w czacie (obraz) → renderer pokaże go inline.
                if not stream.emit({"type": "artifact", "artifact": art}):
                    stop.set()

            def tool_handler(name: str, args: dict) -> str:
                # M20: narzędzia mediów obsługujemy lokalnie; pozostałe → MCP.
                if name in chat_media_tools.MEDIA_TOOL_NAMES:
                    return chat_media_tools.handle_media_tool(backend, name, args, emit_artifact)
                return mcp_tool_handler(name, args)

            def worker() -> None:
                try:
                    try:
                        result = responses_client.stream_response(
                            messages, model=model,
                            api_key_provider=backend.get_api_key,
                            temperature=temperature,
                            reasoning_effort=reasoning_effort,  # M19-B9
                            tools=tools,
                            # "on" wymusza search; "auto" zostawia decyzję modelowi.
                            tool_choice="required" if search_mode == "on" else None,
                            on_delta=on_delta, on_tool=on_tool, stop_flag=stop.is_set,
                            # M14-B2/B3: narzędzia MCP lokalne (function) + remote (xAI).
                            function_tools=fn_tools or None,
                            tool_handler=tool_handler if fn_tools else None,
                            remote_tools=remote_tools or None,
                        )
                        full = result["text"]
                    except Exception:
                        if got["any"] or has_tools or model.lower().startswith("grok-5"):
                            # Już streamowaliśmy ALBO to tura z narzędziami (search/MCP
                            # nie istnieją w legacy chat/completions) ALBO model
                            # Responses-only (grok-5-beta) → bez cichego fallbacku; zgłoś błąd.
                            raise
                        # Czysty czat: Responses zawiodło przed pierwszą deltą →
                        # spadnij na legacy chat/completions (wciąż działa).
                        full = backend.api.chat_completion_stream(
                            messages, model=model, temperature=temperature,
                            on_delta=on_delta, stop_flag=stop.is_set,
                        )
                        result = {"text": full, "citations": [], "usage": {}, "tool_calls": 0}
                    # M10-F2/F6: źródła + koszt po zakończeniu streamu (przed 'done').
                    if result.get("citations"):
                        stream.emit({"type": "citations", "citations": result["citations"]})
                    if result.get("usage") or result.get("tool_calls"):
                        stream.emit({"type": "usage", "usage": result.get("usage") or {},
                                     "tool_calls": result.get("tool_calls", 0)})
                    stream.emit({"type": "done", "full": full})
                    # M9-B2: zapisz turę do wspólnej historii huba (po zakończeniu
                    # strumienia, poza gorącą pętlą; błędy połykane w record_event).
                    # Tekst = odpowiedź; prompt usera + koszt/źródła w meta (FTS).
                    prompt = _last_user_text(messages)
                    if full or prompt:
                        backend.record_event(
                            mode="chat", text=full or "",
                            meta={"prompt": prompt, "model": model,
                                  "provider": "xai", "search_mode": search_mode,
                                  "tool_calls": result.get("tool_calls", 0),
                                  "usage": result.get("usage") or {},
                                  "citations": [c.get("url") for c in result.get("citations", [])]},
                        )
                except Exception as exc:  # noqa: BLE001
                    stream.emit({"type": "error", "error": masked_error(exc, "Chat request failed")})

            t = threading.Thread(target=worker, daemon=True)
            current["thread"] = t
            stream.track(t)   # P0-9: dołączony przy zamykaniu (bez pracy po rozłączeniu)
            t.start()

        def _busy() -> bool:
            t = current["thread"]
            return t is not None and t.is_alive()

        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                mtype = msg.get("type")
                if mtype == "stop":
                    if current["stop"] is not None:
                        current["stop"].set()   # P1-3: zatrzymaj bieżący request (nie czyść!)
                elif mtype == "chat":
                    if _busy():
                        # P1-3: single-flight — nie startuj drugiego workera na tej samej kolejce.
                        await stream.send({"type": "error",
                                           "error": "A response is already streaming; send 'stop' first."})
                        continue
                    messages = list(msg.get("messages") or [])
                    # P2-3.2-d: ogranicz messages[] z WS (liczba/rozmiar/data-URI) jak REST.
                    # Błąd = zamaskowana ramka + continue (jak temperature niżej, nie break).
                    try:
                        V.validate_ws_messages(messages)
                    except ValueError:
                        await stream.send({"type": "error",
                                           "error": "Message payload too large or malformed."})
                        continue
                    system_prompt = (msg.get("system_prompt") or "").strip()
                    # M22: doklej instrukcje aktywnego projektu czatu (system prompt per
                    # projekt) PRZED globalnym promptem z ramki. Jedno źródło prawdy w backendzie.
                    # getattr — atrapy backendu (self-checki) mogą nie mieć current_project.
                    cur_proj = getattr(backend, "current_project", None)
                    if callable(cur_proj):
                        try:
                            proj = cur_proj()
                            if proj is not None and getattr(proj, "instructions", ""):
                                system_prompt = (proj.instructions.strip() + "\n\n" + system_prompt).strip()
                        except Exception:
                            log.warning("Could not load project instructions", exc_info=True)
                    if system_prompt:
                        messages = [{"role": "system", "content": system_prompt}] + messages
                    provider_id = normalize_provider_id(
                        msg.get("provider") or "xai", ACTIVE_CHAT_PROVIDER_IDS
                    )
                    registry = get_model_registry()
                    if provider_id is None:
                        await stream.send({"type": "error", "error": "Unknown chat provider."})
                        continue

                    def default_google_model() -> str:
                        default_google = registry.default_for("google", "chat")
                        return default_google.id if default_google else ""

                    def default_xai_model() -> str:
                        return backend.read_settings().get(
                            "chat_model"
                        ) or config.DEFAULT_CHAT_MODEL

                    def default_openai_model() -> str:
                        default_openai = registry.default_for("openai", "chat")
                        return default_openai.id if default_openai else ""

                    default_model = {
                        "xai": default_xai_model,
                        "google": default_google_model,
                        "openai": default_openai_model,
                    }[provider_id]
                    model = msg.get("model") or default_model()
                    descriptor = registry.find(provider_id, model)
                    # xAI może zwrócić z /v1/models nowszy model niż commitowany
                    # fallback registry. Zachowujemy tę dotychczasową elastyczność;
                    # Google pozostaje ścisłe, bo jego UI bazuje na naszym registry.
                    known_dynamic_xai = provider_id == "xai" and str(model).startswith("grok-")
                    if descriptor is None and not known_dynamic_xai:
                        await stream.send({"type": "error", "error": (
                            f"The selected model '{model}' is not available for {provider_id}."
                        )})
                        continue
                    try:
                        temperature = float(msg.get("temperature", 0.7))
                    except (TypeError, ValueError):
                        temperature = 0.7  # złe temperature nie może wywrócić pętli odbioru (por. P1-8)
                    # M10-B2: tryb live-searcha (auto/on/off) + źródła; domyślnie OFF,
                    # by istniejący klient (bez tych pól) zachował się jak dotąd i nie
                    # ponosił kosztu narzędzi serwerowych bez zgody (BYO-key).
                    search_mode = (msg.get("search_mode") or "off").lower()
                    if search_mode not in ("auto", "on", "off"):
                        search_mode = "off"
                    sources = msg.get("sources") or None
                    # M19-B9: reasoning_effort z ramki (selektor UI) z fallbackiem na
                    # ustawienie aplikacji (`chat_effort`); niepoprawne → None (pominięte).
                    reasoning_effort = V.normalize_effort(
                        msg.get("reasoning_effort")
                        or backend.read_settings().get("chat_effort")
                    )
                    # M10-B3/B4: wizja i dokumenty wymagają rodzin grok-4/grok-5 — czytelny
                    # komunikat zamiast niejasnego błędu API na modelu text-only.
                    if provider_id == "xai" and _has_rich_input(messages) and not _is_grok4(model):
                        await stream.send({"type": "error", "error": (
                            f"Image and document input require a grok-4 or grok-5 model. The selected "
                            f"model '{model}' is text-only — switch models or remove the attachment.")})
                        continue
                    if descriptor is not None and _has_rich_input(messages) and not (
                        {"image", "document"} & set(descriptor.capabilities.input_modalities)
                    ):
                        await stream.send({"type": "error", "error": (
                            f"The selected model '{model}' does not accept attachments."
                        )})
                        continue
                    worker_starters = {
                        "xai": lambda: start_worker(
                            messages, model, temperature, search_mode, sources,
                            reasoning_effort,
                        ),
                        "google": lambda: start_google_worker(
                            messages, model, temperature, reasoning_effort,
                        ),
                        "openai": lambda: start_openai_worker(
                            messages, model, search_mode, reasoning_effort,
                        ),
                    }
                    worker_starters[provider_id]()
        except WebSocketDisconnect:
            pass
        finally:
            # P1-3: zatrzymaj bieżący request; WsStream.aclose() dołączy workera
            # (≤5 s) i domknie sender — bez czytania z xAI po rozłączeniu.
            if current["stop"] is not None:
                current["stop"].set()
