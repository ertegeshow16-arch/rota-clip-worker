# Bütçe ve GCP (denetim: 27 Aralık 2026, 20:00–20:15 UTC+3, salt okunur)

- Proje: `voltgridnews` (no 301261432106), hesap `ertegeshow16@gmail.com`, faturalandırma açık: `01E764-8ACDAD-6D5780`.
- Bütçe uyarısı: `voltgrid-cloud-workers-guardrail`, aylık 2500 TRY.
- Proje bütçe sınırı: 15 USD.
- Cloud Run us-central1: `voltgrid-blender-l4`, `voltgrid-webgl-render-worker`, `voltgrid-yt-clip-worker`.
  Mevcut klip işçisi Webshare proxy kullanıyor ve anahtarı düz ortam değişkeninde tutuyor (değer buraya yazılmadı).
- Firestore: API kapalı, veritabanı yok. Datastore API açık ama `(default)` veritabanı yok.
- Secret Manager: API kapalı.
- GCS: `run-sources-voltgridnews-us-central1`, `voltgrid-r52-bundles`. Artifact Registry: `cloud-run-source-deploy` (DOCKER).
- Vertex AI Claude: `claude-sonnet-5-6` → HTTP 429 (global_online_prediction_requests_per_base_model, kota artırımı gerekli).
  `claude-opus-5-6` → HTTP 403 (Anthropic için veri paylaşımı açılmalı).

## Tahmini aylık maliyet
Cloud Run ücretsiz kotası (faturalandırma hesabı başına aylık): 180.000 vCPU-sn, 360.000 GiB-sn, 2M istek.
Örnek: ayda 300 klip × 120 sn × 1 vCPU / 1 GiB ≈ 36.000 vCPU-sn → kota içinde, ~0 USD.
Firestore ücretsiz kotası içinde ~0 USD. Secret Manager: 6 aktif sürüm ücretsiz. Tailscale Personal: 0 USD.
Kota aşılırsa bile 1 vCPU/1 GiB ile birkaç yüz saatlik kullanım 15 USD'nin çok altında kalır. Boşta maliyet yok (min-instances 0).
