# Mimari

```
Ajan / API  --Bearer token-->  Cloud Run (rota-clip-worker, us-central1, min 0 / max 2)
                                   |  tailscaled --tun=userspace-networking
                                   |  SOCKS5/HTTP proxy localhost:1055
                                   v
                             Tailscale tailnet --> Ev Exit Node (Ege'nin ev cihazı) --> Ev internet IP --> YouTube
                                   |
                             yt-dlp (+ffmpeg) --> Google Drive Rota_Clips (yapılandırılabilir)  veya  GCS/R2  --> link
                             iş durumu --> Firestore (yoksa SQLite)
```

## Uçlar
- `GET /health` — açık, kimlik istemez (Cloud Run sağlık kontrolü).
- `GET /proxy-check` — doğrudan IP ile proxy IP'sini karşılaştırır.
- `POST /clip` `{url, start, end, max_height?, destination?}`
- `POST /audio` `{url, audio_format?}`
- `POST /transcript` `{url, languages?}`
- `GET /jobs/{job_id}`
- `GET /store` — hangi iş deposunun kullanıldığı.

İşler istek içinde senkron çalışır (Cloud Run istek dışında CPU vermez). `/jobs` sonucu sonradan okumak içindir.

## Sınırlar
- Sadece herkese açık YouTube URL'leri. Çerez, PO token veya bot kontrolü aşma yok.
- Örnek başına aynı anda tek medya işi.
