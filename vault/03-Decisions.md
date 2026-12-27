# Kararlar

1. Birincil platform: Google Cloud Run `us-central1`, min 0 / max 2, 1 vCPU, 1 GiB, concurrency 1. (Modal beklemede.)
2. Tailscale userspace networking; TUN/NET_ADMIN gerekmez. Çıkış: `--exit-node`. Ephemeral özellik auth key'de seçilir.
3. İş deposu: Firestore; yoksa otomatik SQLite.
4. Teslim: Drive `Rota_Clips` (DEFAULT_DRIVE_FOLDER) önce, olmazsa GCS.
5. LLM: Vertex AI Claude (prompt caching zorunlu), kota yoksa `agy` fallback.
6. Kimlik: uygulama içi Bearer token + Cloud Run IAM (`--no-allow-unauthenticated`).

## Açık sorular
- Exit node hangi cihaz olacak (ev bilgisayarı, Raspberry Pi, OpenWrt)?
- Drive klasörü servis hesabıyla paylaşılacak mı, yoksa GCS mi kullanılacak?
- Mevcut `voltgrid-yt-clip-worker` içindeki düz metin API anahtarı ve proxy parolası Secret Manager'a taşınmalı; ayrıca döndürülmesi düşünülmeli.
