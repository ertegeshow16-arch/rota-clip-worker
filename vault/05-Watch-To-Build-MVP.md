---
title: Watch-to-Build MVP
date: 2026-12-27
version: 0.4.0
tags:
  - rota-clip-worker
  - watch-to-build
  - brainstorm
  - mvp
brainstorm:
  platform: Vertex AI Gemini (project voltgridnews, location global)
  model: gemini-3.1-pro-preview
  note: gemini-2.5-flash and gemini-2.5-pro returned 404 on this project; gemini-3.1-pro-preview was used instead.
  members:
    - role: ecc-architect
    - role: ecc-security-reviewer
    - role: karpathy-simplicity-reviewer + ponytail-simplicity-reviewer
    - role: impeccable-finish-reviewer (product & UX)
---

# Watch-to-Build MVP (v0.4.0)

Back to [[00-Index]]; see [[01-Architecture]], [[03-Decisions]], [[04-Swarm-Review]].

> [!summary] Özet
> Rota, bir YouTube eğitim videosunu **izleyip** Claude/ChatGPT ajanına **kısa ve temiz bir yapım planı (Build Blueprint)** veren "Watch-to-Build" platformuna dönüşüyor. Ajan bu planla Docker Linux sandbox içinde örnek projeyi adım adım kurar ve görsel kanıt (PNG / MP4 / ekran görüntüsü) döndürür.
> Bugün teslim edilen: `app/blueprint.py`, `POST /blueprint` + MCP `watch_to_build_blueprint`, opsiyonel Apify residential fallback kancası, `docker/sandbox/` imajı ve testler. 35 dakikalık, ~275 bin karakterlik sentetik transkript **~1.2K tahmini token**'lık blueprint'e indi (bütçe 3.5K).

## 1. Obscura gerçekte ne? (repo: `/workspace/rota-tools/obscura`, Apache-2.0)

- Rust ile yazılmış, **Chromium süreci olmadan** çalışan headless tarayıcı motoru; JavaScript'i V8 ile çalıştırır, **Chrome DevTools Protocol** sunar (Puppeteer `connect`, Playwright `connectOverCDP`).
- Kendi render motoru var: ekran görüntüsü, CDP screencast, PDF. **WebGL yalnızca deneysel Linux x86-64 önizlemesinde** (bubblewrap gerekir); standart sürümlerde WebGL yok. Medya oynatma Chromium'dan farklı olabilir.
- CLI: `obscura fetch`, `obscura serve` (CDP :9222), `obscura scrape`, `obscura mcp` (stdio veya `--http`, `/mcp`).
- MCP araçları: `browser_navigate`, `browser_snapshot`, `browser_screenshot`, `browser_pdf`, `browser_click`, `browser_fill`, `browser_type`, `browser_press_key`, `browser_select_option`, `browser_evaluate`, `browser_wait_for`, `browser_network_requests`, `browser_console_messages`, `browser_close`.
- `--proxy` HTTP/SOCKS5 (kimlik doğrulamalı), `--stealth` (TLS parmak izi, 3.520 alan adlı izleyici listesi, fingerprint rastgeleleştirme). Stealth; Cloudflare/Datadome/Akamai challenge'larını, CAPTCHA'yı ve IP bazlı engeli çözmez.
- Varsayılan olarak özel/iç IP'leri engeller (SSRF koruması). Docker imajı distroless, root olmayan uid 65532, ~57 MB; CDP `OBSCURA_CDP_TOKEN` ile korunabilir.

**Rota mimarisindeki yeri:** Obscura, sandbox içinde ajanın doküman/asset araştırması ve normal web sayfalarının görsel kontrolü için hafif bir "Obscura-style agent browser" katmanı olabilir. **Three.js/WebGL önizlemesi ve video için uygun değil**; görsel kanıt için sandbox'a Playwright + Chromium (SwiftShader ile WebGL) koyduk ve bunu gerçek imajda `webgl:ok` ile doğruladık. Obscura v0.4 imajına dahil edilmedi (kapsam kararı, aşağıda).

## 2. Vertex AI ekip beyin fırtınası (gerçek çağrılar)

Her uzman, repodaki kendi persona dosyasıyla (`.agents/agents/<rol>/agent.md`) ayrı bir Vertex AI Gemini çağrısı olarak çalıştı; dördü paralel koştu, hepsi `STOP` ile bitti.

| Uzman | Persona | Öne çıkan görüş |
| --- | --- | --- |
| Mimar | `ecc-architect` | Blueprint **deterministik** olsun (sunucuda LLM maliyeti yok); sandbox kullanıcının kendi Docker'ında çalışsın (0 USD, Rota sunucusunda kod çalıştırma riski yok); Obscura araştırma için, Chromium WebGL doğrulaması için; residential çıkış yalnızca YouTube için, sandbox kullanıcının kendi IP'sinden çıksın. |
| Güvenlik | `ecc-security-reviewer` | Tutorial kodunu çalıştırmak "tasarım gereği kod çalıştırma"dır: non-root, `cap_drop: ALL`, `no-new-privileges`, `pids_limit`, CPU/RAM limiti; sandbox'a **hiçbir sır** (Apify token, bearer) verilmesin; transkript güvenilmeyen veri olarak işaretlensin; GCP metadata (`169.254.169.254`) erişimi engellensin; `privileged` / `network_mode: host` yasak. |
| Sadelik | `karpathy` + `ponytail` | Sunucuda LLM ile özetleme yok; sandbox orkestrasyon API'si yok, sadece statik compose; canlı tarayıcı yayını yok, kanıt dosya olarak dönsün. Obscura'yı ve ağır bağımlılıkları ertele. Apify fallback kalsın çünkü veri merkezi IP'si 0/11 engelli. |
| Ürün / UX | `impeccable-finish-reviewer` | Demo akışları: Blender sahnesi → PNG, Three.js → ekran görüntüsü, ffmpeg kurgu tarifi → MP4, C++ derleme → çalışan binary, AI video pipeline → önizleme. Yanıt şeması kompakt olsun; `cache_control` açıkça belirtilsin. |

> [!warning] Düzeltilen iddialar
> Ürün uzmanı Three.js ekran görüntüsünü Obscura ile almayı önerdi; gerçek repoda standart Obscura sürümlerinde WebGL yok, bu yüzden Chromium seçildi. Sadelik uzmanı Playwright ve Blender'ı tamamen çıkarmak istedi; Playwright görsel kanıt için varsayılan olarak kaldı, Blender ise `WITH_BLENDER=1` build argümanıyla isteğe bağlı yapıldı.

### En önemli mimari kararlar
1. **Deterministik, LLM'siz blueprint**: özetleme maliyetini kullanıcının kendi Claude/ChatGPT'si üstlenir; Rota 0 USD ek maliyetle çalışır.
2. **Prompt caching dostu yapı**: her video için aynı olan `cacheable_prefix` ayrı alanda döner ve `prompt_cache.cache_control = {"type": "ephemeral"}` ile işaretlenir; videoya özel kısım ondan sonra gelir.
3. **Temiz bağlam**: bölümler, zaman damgalı ana adımlar, komut/kod/ayar ipuçları, incelenecek kare zamanları ve doğrulama listesi; ham transkript dönmez.
4. **Yerel, sertleştirilmiş sandbox**: `docker/sandbox/`; root değil, yetki yükseltme kapalı, tüm capability'ler düşürülmüş, PID/RAM/CPU limitli, sır içermez.
5. **Residential fallback kancası**: normal çıkış başarısız olursa ve `APIFY_ACTOR_ID` + `APIFY_TOKEN` (Secret Manager `rota-apify-token`) tanımlıysa Apify actor'ü denenir.

## 3. Akış

```
Kullanıcı → Claude / ChatGPT
   │  watch_to_build_blueprint(url)         (MCP /mcp  veya  POST /blueprint)
   ▼
Cloud Run rota-clip-worker ── yt-dlp (client cascade) ── egress: direct | byo | tailscale
   │                                   └─ başarısızsa → Apify residential actor (opsiyonel)
   ▼
app/blueprint.py → cacheable_prefix + blueprint (chapters, steps, hints, keyframes, verify) + markdown
   ▼
Ajan → docker/sandbox (Python 3.12, Node 22, g++, cmake, ffmpeg, Chromium, opsiyonel Blender)
   ▼
/workspace/project/proof/ → PNG / MP4 / ekran görüntüsü = görsel kanıt
```

## 4. Token bütçesi (ölçüm)

| Parça | Tahmini token |
| --- | --- |
| `cacheable_prefix` (statik) | ~231 |
| Blueprint markdown (35 dk, 275.146 karakter sentetik transkript) | ~994 |
| **Toplam** | **~1.225** (bütçe 3.500; ham transkript ~68.8K token, ~69× sıkıştırma) |

Token sayıları tahmindir (karakter/4), tokenizer çıktısı değildir.

## 5. Yol haritası

### Faz 1 — bugün yapıldı (v0.4.0)
- `app/blueprint.py`: temiz bağlamlı Build Blueprint üretici.
- `POST /blueprint` ve MCP `watch_to_build_blueprint`; `APP_VERSION = 0.4.0`.
- `app/apify_fallback.py`: opsiyonel Apify kancası (sır kodda yok).
- `docker/sandbox/Dockerfile`, `docker-compose.yml`, `verify.sh`: imaj derlendi ve smoke test geçti (C++, ffmpeg MP4, Chromium WebGL ekran görüntüsü).
- `tests/`: 12 test geçti.

### Faz 2 — canlı uçtan uca
- Apify actor'ünün dataset'e tam transkripti (`vtt` veya `segments`) yazması: mevcut test actor'ü yalnızca altyazı boyutunu ve 120 karakterlik parçayı saklıyor, bu yüzden kanca bugün "transcript yok" hatası döndürür.
- v0.4.0'ı Cloud Run'a yayınlamak ve gerçek residential çıkışla `/blueprint` canlı testi.
- `watch_video` ile blueprint'teki kare zamanlarından seçili kareleri döndürmek.

### Faz 3 — çok amaçlı ürün
- Sandbox içinden Obscura MCP'yi isteğe bağlı doküman tarayıcısı olarak eklemek.
- Görsel karşılaştırma: üretilen kanıtı tutorial karesiyle karşılaştırıp otomatik düzeltme döngüsü.
- Hazır şablonlar: Blender, Three.js, ffmpeg, C++, AI video pipeline.

## 6. Bilinen sınırlar
- Blueprint sezgisel (regex + anahtar kelime) çıkarım yapar; konuşmada geçen komutları yakalar, ekranda gösterilip söylenmeyen kodu yakalayamaz. Bu durumda ajan ilgili zaman aralığı için `watch_video` çağırmalıdır.
- Test transkripti sentetiktir: bu makineden YouTube 403 döndü ve önceki Apify çalışmasının VTT dosyası diskte yok.

### v0.4.1 — korunan teknik değerler ve video kareleri
- `blueprint.extracted_literals`: hex renkler, API/geometri/shader tanımlayıcıları ve sayısal parametreler tam transkriptten çıkarılır ve sıkıştırmada atılmaz.
- Stack tespiti kelime sınırıyla çalışır; `three.js` için gerçek Three.js / WebGL / GLSL sinyali gerekir.
- `POST /blueprint` ve `watch_to_build_blueprint`: `include_frames` (varsayılan false), `max_frames` (varsayılan 4, en fazla 6). Sonuçta `frames` listesi (640px JPEG data URL).
- Apify Actor build 0.1.5 kareleri residential çıkışla çözer.
