// Faza-G: heurystyka, które modele Grok wspierają parametr `reasoning_effort`.
// To TYLKO wskazówka UI — źródłem prawdy jest API, a backend i tak gracefully ponawia
// żądanie BEZ effortu, gdy serwer je odrzuci (4xx) — patrz `caelo_core/agent/llm.py` i
// `responses_client.py`. Dlatego zwracamy `false` JEDYNIE dla modeli, o których wiemy na
// pewno, że NIE wspierają effortu (xAI zwraca błąd); nowe/nieznane → `true` (brak fałszywych
// ostrzeżeń; realną niezgodność wychwyci fallback backendu).
//
// Wsparcie (docs.grok.com): grok-5-beta (low/medium/high/max, domyślnie medium),
// grok-4.7 i grok-4.6 (low/medium/high/xhigh), grok-4.5 (low/medium/high, domyślnie high),
// grok-4.3, grok-4.20-*-reasoning, grok-4.20-multi-agent, rodzina grok-3-mini. Brak wsparcia (4xx):
// grok-4, grok-build-*, grok-3 (nie-mini), warianty *-non-reasoning.
export function modelSupportsEffort(model: string): boolean {
  const m = (model || '').toLowerCase().trim()
  if (!m) return true
  if (m.includes('non-reasoning')) return false // np. grok-4.20-0309-non-reasoning
  if (m.startsWith('grok-build')) return false // grok-build-0.1
  if (m === 'grok-4' || m.startsWith('grok-4-')) return false // grok-4 family (NIE grok-4.x)
  if (m.startsWith('grok-3') && !m.includes('mini')) return false // grok-3 (tylko -mini wspiera)
  return true // grok-5-beta / grok-4.3+ / grok-4.20-*-reasoning / multi-agent / grok-3-mini / nieznane
}

/** Czy model dokumentuje poziom `xhigh` (grok-4.7/4.6, grok-4.20-multi-agent,
 *  rodziny OpenAI gpt-5.6-* / gpt-6-* oraz Google gemini-4-neon / gemini-4-hydrogen /
 *  gemini-helium). Odwrotna polityka niż w `modelSupportsEffort`: pokazujemy `xhigh`
 *  TYLKO dla modeli, o których wiemy, że go znają — nieznany model dostałby 4xx i
 *  backend cofnąłby się do żądania BEZ effortu. */
export function modelSupportsXhighEffort(model: string): boolean {
  const m = (model || '').toLowerCase().trim()
  return (
    m.startsWith('grok-4.7') ||
    m.startsWith('grok-4.6') ||
    m.startsWith('grok-4.20-multi-agent') ||
    m.startsWith('gpt-5.6') ||
    m.startsWith('gpt-6') ||
    m.startsWith('gemini-4-neon') ||
    m.startsWith('gemini-4-hydrogen') ||
    m.startsWith('gemini-helium')
  )
}

/** Czy model dokumentuje poziom `max` (grok-5-beta oraz rodziny OpenAI gpt-5.6-* / gpt-6-*).
 *  Ta sama ostrożna polityka co przy `xhigh`: pokazujemy `max` TYLKO tam, gdzie jest
 *  udokumentowany, bo na pozostałych modelach 4xx cofa wybór do domyślnego effortu. */
export function modelSupportsMaxEffort(model: string): boolean {
  const m = (model || '').toLowerCase().trim()
  return m.startsWith('grok-5') || m.startsWith('gpt-5.6') || m.startsWith('gpt-6')
}
