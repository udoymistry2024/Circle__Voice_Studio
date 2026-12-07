(function () {
  "use strict";

  const SAMPLE_RATE = 24000;
  const CHANNELS = 1;
  const BITS_PER_SAMPLE = 16;
  const OUTPUTS_DIR = "outputs";
  const INDEX_FILE = "outputs/index.json";
  const STORAGE_BASE_URL_KEY = "circle_studio_mobile_base_url";
  const STORAGE_API_KEY_KEY = "circle_studio_mobile_api_key";

  const PREVIEW_SAMPLES = {
    bn: "হ্যালো! আমি সার্কেল স্টুডিওর একটি ভয়েস। আজকের স্ক্রিপ্টের জন্য প্রস্তুত?",
    en: "Hello! This is a Circle Studio voice preview. Ready to bring your script to life?",
    hi: "नमस्ते! यह सर्कल स्टूडियो की आवाज़ का प्रीव्यू है।",
  };

  const upstreamFetch = window.fetch.bind(window);
  const blobCache = new Map();
  const jobs = new Map();
  let outputsIndex = null;
  let indexLoadedPromise = null;

  function getPlugins() {
    const cap = window.Capacitor || {};
    return cap.Plugins || {};
  }

  function normalizeBaseUrl(raw) {
    let url = String(raw || "").trim();
    if (!url) return "";
    if (!/^https?:\/\//i.test(url)) {
      const isLocal = /^(localhost|127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/i.test(url);
      url = (isLocal ? "http://" : "https://") + url;
    }
    return url.replace(/\/+$/, "");
  }

  function buildAuthHeaders(apiKey, extra = {}) {
    const headers = Object.assign({ "ngrok-skip-browser-warning": "true" }, extra);
    const key = String(apiKey || "").trim();
    if (key) {
      headers.Authorization = `Bearer ${key}`;
    }
    return headers;
  }

  function jsonResponse(data, status = 200) {
    return new Response(JSON.stringify(data), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  }

  function formatTimestamp(dateObj = new Date()) {
    const pad = (n) => String(n).padStart(2, "0");
    return `${dateObj.getFullYear()}-${pad(dateObj.getMonth() + 1)}-${pad(dateObj.getDate())} ${pad(
      dateObj.getHours()
    )}:${pad(dateObj.getMinutes())}`;
  }

  function sanitizeVoiceSlug(voice) {
    const raw = String(voice || "take")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_+|_+$/g, "");
    return (raw || "take").slice(0, 14);
  }

  function makeShortFilename(voice, items) {
    const slug = sanitizeVoiceSlug(voice);
    const used = new Set((items || []).map((x) => x.filename));
    for (let i = 1; i < 9999; i++) {
      const num = String(i).padStart(2, "0");
      const name = `cs_${slug}_${num}.wav`;
      if (!used.has(name)) return name;
    }
    return `cs_${slug}_${Date.now().toString(36)}.wav`;
  }

  function uint8ToBase64(bytes) {
    let binary = "";
    const chunkSize = 0x8000;
    for (let i = 0; i < bytes.length; i += chunkSize) {
      const slice = bytes.subarray(i, Math.min(i + chunkSize, bytes.length));
      binary += String.fromCharCode.apply(null, slice);
    }
    return btoa(binary);
  }

  function base64ToUint8(b64) {
    const clean = String(b64 || "").replace(/^data:[^;]+;base64,/, "");
    const binary = atob(clean);
    const len = binary.length;
    const out = new Uint8Array(len);
    for (let i = 0; i < len; i++) {
      out[i] = binary.charCodeAt(i);
    }
    return out;
  }

  function extractPcmIfWav(bytes) {
    if (bytes.length < 44) return bytes;
    const riff = String.fromCharCode(bytes[0], bytes[1], bytes[2], bytes[3]);
    if (riff !== "RIFF") {
      // Raw PCM s16le
      return bytes.subarray(0, bytes.length & ~1);
    }
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    let offset = 12;
    while (offset + 8 <= bytes.length) {
      const id = String.fromCharCode(
        bytes[offset],
        bytes[offset + 1],
        bytes[offset + 2],
        bytes[offset + 3]
      );
      const size = view.getUint32(offset + 4, true);
      const dataStart = offset + 8;
      if (id === "data") {
        const end = Math.min(bytes.length, dataStart + size);
        return bytes.subarray(dataStart, end & ~1);
      }
      offset = dataStart + size + (size % 2);
    }
    return bytes.subarray(44);
  }

  function cleanPcmChunk(pcmBytes, aggressive = true) {
    const usableLen = pcmBytes.length & ~1;
    const sampleCount = Math.floor(usableLen / 2);
    if (sampleCount < 240) {
      return pcmBytes.subarray(0, usableLen);
    }
    const view = new DataView(pcmBytes.buffer, pcmBytes.byteOffset, usableLen);
    const samples = new Int16Array(sampleCount);
    for (let i = 0; i < sampleCount; i++) {
      samples[i] = view.getInt16(i * 2, true);
    }

    const silenceThresh = 95;
    let start = 0;
    while (start < sampleCount && Math.abs(samples[start]) < silenceThresh) {
      start++;
    }
    start = Math.max(0, start - 120);

    let end = sampleCount;
    while (end > start && Math.abs(samples[end - 1]) < silenceThresh) {
      end--;
    }
    end = Math.min(sampleCount, end + 240);

    if (aggressive && end - start > SAMPLE_RATE * 0.5) {
      const win = Math.floor(SAMPLE_RATE * 0.04);
      let scan = end;
      while (scan - win > start + Math.floor(SAMPLE_RATE * 0.25)) {
        let zcr = 0;
        let sumSq = 0;
        let prev = samples[scan - win];
        for (let j = scan - win + 1; j < scan; j++) {
          const cur = samples[j];
          if ((prev >= 0 && cur < 0) || (prev < 0 && cur >= 0)) zcr++;
          sumSq += cur * cur;
          prev = cur;
        }
        const rms = Math.sqrt(sumSq / win);
        if (rms > 240 && zcr / win > 0.36 && scan > end - SAMPLE_RATE * 0.6) {
          scan -= win;
        } else {
          break;
        }
      }
      end = Math.max(start + 240, scan);
    }

    const trimmedLen = Math.max(0, end - start);
    if (trimmedLen === 0) {
      return new Uint8Array(0);
    }

    const fadeIn = Math.min(240, Math.floor(trimmedLen / 4));
    const fadeOut = Math.min(360, Math.floor(trimmedLen / 4));
    const out = new Uint8Array(trimmedLen * 2);
    const outView = new DataView(out.buffer);
    for (let i = 0; i < trimmedLen; i++) {
      let s = samples[start + i];
      if (i < fadeIn) {
        s = Math.round((s * i) / fadeIn);
      } else if (i >= trimmedLen - fadeOut) {
        const rem = trimmedLen - 1 - i;
        s = Math.round((s * rem) / fadeOut);
      }
      outView.setInt16(i * 2, s, true);
    }
    return out;
  }

  function encodeWav(pcmBytes) {
    const out = new Uint8Array(44 + pcmBytes.length);
    const view = new DataView(out.buffer);
    const writeAscii = (offset, str) => {
      for (let i = 0; i < str.length; i++) {
        out[offset + i] = str.charCodeAt(i);
      }
    };
    const byteRate = (SAMPLE_RATE * CHANNELS * BITS_PER_SAMPLE) / 8;
    const blockAlign = (CHANNELS * BITS_PER_SAMPLE) / 8;

    writeAscii(0, "RIFF");
    view.setUint32(4, 36 + pcmBytes.length, true);
    writeAscii(8, "WAVE");
    writeAscii(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, CHANNELS, true);
    view.setUint32(24, SAMPLE_RATE, true);
    view.setUint32(28, byteRate, true);
    view.setUint16(32, blockAlign, true);
    view.setUint16(34, BITS_PER_SAMPLE, true);
    writeAscii(36, "data");
    view.setUint32(40, pcmBytes.length, true);
    out.set(pcmBytes, 44);
    return out;
  }

  function splitScriptIntoChunks(text, maxChars = 1200) {
    const cleanText = String(text || "").replace(/\r\n/g, "\n").trim();
    if (!cleanText) return [];
    const limit = Math.max(80, Math.min(2000, Number(maxChars) || 1200));
    const paragraphs = cleanText.split(/\n\s*\n+/).map((p) => p.trim()).filter(Boolean);
    const chunks = [];

    paragraphs.forEach((para, pIdx) => {
      const collapsed = para.replace(/\s+/g, " ").trim();
      if (collapsed.length <= limit) {
        chunks.push({ text: collapsed, paragraphBreakAfter: pIdx < paragraphs.length - 1 });
        return;
      }
      const sentences = collapsed.match(/[^.!?।|\n]+[.!?।|]*\s*/g) || [collapsed];
      let current = "";
      for (const rawSent of sentences) {
        const sent = rawSent.trim();
        if (!sent) continue;
        if (sent.length > limit) {
          if (current) {
            chunks.push({ text: current.trim(), paragraphBreakAfter: false });
            current = "";
          }
          const words = sent.split(/\s+/);
          for (const w of words) {
            if ((current + " " + w).trim().length > limit && current) {
              chunks.push({ text: current.trim(), paragraphBreakAfter: false });
              current = w;
            } else {
              current = (current + " " + w).trim();
            }
          }
        } else if ((current + " " + sent).trim().length > limit && current) {
          chunks.push({ text: current.trim(), paragraphBreakAfter: false });
          current = sent;
        } else {
          current = (current + " " + sent).trim();
        }
      }
      if (current) {
        chunks.push({
          text: current.trim(),
          paragraphBreakAfter: pIdx < paragraphs.length - 1,
        });
      }
    });
    return chunks;
  }

  function buildSilencePcm(ms) {
    const clamped = Math.max(0, Math.min(3000, Number(ms) || 0));
    const sampleCount = Math.floor((SAMPLE_RATE * clamped) / 1000);
    return new Uint8Array(sampleCount * 2);
  }

  async function remoteJson(url, options = {}) {
    const { CapacitorHttp } = getPlugins();
    if (CapacitorHttp && typeof CapacitorHttp.request === "function") {
      const res = await CapacitorHttp.request({
        url,
        method: options.method || "GET",
        headers: options.headers || {},
        data: options.data,
        responseType: "json",
        connectTimeout: 25000,
        readTimeout: 120000,
      });
      const parsed =
        typeof res.data === "string"
          ? (() => {
              try {
                return JSON.parse(res.data);
              } catch (_e) {
                return { error: res.data };
              }
            })()
          : res.data;
      if (res.status < 200 || res.status >= 300) {
        const errField = parsed?.error;
        const msg =
          (typeof errField === "object" ? errField?.message : errField) ||
          parsed?.detail ||
          `Server returned HTTP ${res.status}`;
        throw new Error(String(msg));
      }
      return parsed;
    }

    const resp = await upstreamFetch(url, {
      method: options.method || "GET",
      headers: options.headers,
      body: options.data ? JSON.stringify(options.data) : undefined,
    });
    const text = await resp.text();
    let parsed = {};
    try {
      parsed = JSON.parse(text);
    } catch (_e) {
      parsed = { error: text };
    }
    if (!resp.ok) {
      const errField = parsed?.error;
      const msg =
        (typeof errField === "object" ? errField?.message : errField) ||
        parsed?.detail ||
        `HTTP ${resp.status}`;
      throw new Error(String(msg));
    }
    return parsed;
  }

  async function remoteBinary(url, bodyObj, headers = {}) {
    const { CapacitorHttp } = getPlugins();
    if (CapacitorHttp && typeof CapacitorHttp.request === "function") {
      const res = await CapacitorHttp.request({
        url,
        method: "POST",
        headers: Object.assign({ "Content-Type": "application/json" }, headers),
        data: bodyObj,
        responseType: "arraybuffer",
        connectTimeout: 25000,
        readTimeout: 240000,
      });
      if (res.status < 200 || res.status >= 300) {
        throw new Error(`TTS HTTP ${res.status}`);
      }
      if (typeof res.data === "string") {
        return base64ToUint8(res.data);
      }
      if (res.data instanceof ArrayBuffer) {
        return new Uint8Array(res.data);
      }
      if (Array.isArray(res.data)) {
        return new Uint8Array(res.data);
      }
      throw new Error("Unexpected binary response format");
    }

    const resp = await upstreamFetch(url, {
      method: "POST",
      headers: Object.assign({ "Content-Type": "application/json" }, headers),
      body: JSON.stringify(bodyObj),
    });
    if (!resp.ok) {
      throw new Error(`TTS HTTP ${resp.status}`);
    }
    return new Uint8Array(await resp.arrayBuffer());
  }

  async function ensureOutputsIndex() {
    if (outputsIndex !== null) return outputsIndex;
    if (indexLoadedPromise) return indexLoadedPromise;

    indexLoadedPromise = (async () => {
      const { Filesystem } = getPlugins();
      if (!Filesystem) {
        outputsIndex = [];
        return outputsIndex;
      }
      try {
        await Filesystem.mkdir({
          path: OUTPUTS_DIR,
          directory: "DATA",
          recursive: true,
        });
      } catch (_err) {}
      try {
        const res = await Filesystem.readFile({
          path: INDEX_FILE,
          directory: "DATA",
          encoding: "utf8",
        });
        const parsed = JSON.parse(res.data || "[]");
        outputsIndex = Array.isArray(parsed) ? parsed : [];
      } catch (_err) {
        outputsIndex = [];
      }
      return outputsIndex;
    })();
    return indexLoadedPromise;
  }

  async function saveOutputsIndex() {
    const { Filesystem } = getPlugins();
    if (!Filesystem) return;
    await Filesystem.writeFile({
      path: INDEX_FILE,
      data: JSON.stringify(outputsIndex || []),
      directory: "DATA",
      encoding: "utf8",
      recursive: true,
    });
  }

  async function readTakeBytes(filename) {
    const { Filesystem } = getPlugins();
    if (!Filesystem) return null;
    const res = await Filesystem.readFile({
      path: `${OUTPUTS_DIR}/${filename}`,
      directory: "DATA",
    });
    return base64ToUint8(res.data);
  }

  async function getTakeBlobUrl(filename) {
    if (blobCache.has(filename)) {
      return blobCache.get(filename);
    }
    const bytes = await readTakeBytes(filename);
    if (!bytes) return null;
    const url = URL.createObjectURL(new Blob([bytes], { type: "audio/wav" }));
    blobCache.set(filename, url);
    return url;
  }

  async function saveTakeToDevice(filename, wavBytes, meta) {
    const list = await ensureOutputsIndex();
    const { Filesystem } = getPlugins();
    if (Filesystem) {
      await Filesystem.writeFile({
        path: `${OUTPUTS_DIR}/${filename}`,
        data: uint8ToBase64(wavBytes),
        directory: "DATA",
        recursive: true,
      });
    }
    const blobUrl = URL.createObjectURL(new Blob([wavBytes], { type: "audio/wav" }));
    blobCache.set(filename, blobUrl);
    const dlUrl = `/api/audio/${encodeURIComponent(filename)}?download=1`;
    const entry = {
      filename,
      voice: meta.voice || "",
      size_bytes: wavBytes.length,
      duration_s: meta.duration_s,
      created_at: formatTimestamp(new Date()),
      elapsed_s: meta.elapsed_s ?? null,
      audio_url: blobUrl,
      url: blobUrl,
      download_url: dlUrl,
    };
    outputsIndex = [entry, ...list.filter((x) => x.filename !== filename)];
    await saveOutputsIndex();
    return entry;
  }

  function buildSpeechPayload(params, chunkText) {
    const langVal = String(params.lang || params.language || "").trim();
    const payload = {
      model: "maya3",
      input: chunkText,
      voice: params.voice || "anirban",
      response_format: "pcm",
      normalize: params.normalize !== false,
      temperature: Number(params.temperature ?? 0.9),
      top_p: Number(params.top_p ?? 1.0),
      repetition_penalty: Number(params.repetition_penalty ?? 0.8),
    };
    if (langVal && langVal !== "auto") {
      payload.language = langVal;
    }
    if (params.seed !== null && params.seed !== undefined && params.seed !== "") {
      payload.seed = Number(params.seed);
    }
    return payload;
  }

  async function runSynthesisJob(job) {
    const startTs = performance.now();
    const allPcmParts = [];
    const silencePcm = buildSilencePcm(job.params.pause_ms ?? 250);
    const baseUrl = job.baseUrl;
    const headers = buildAuthHeaders(job.apiKey);

    try {
      for (let idx = 0; idx < job.chunks.length; idx++) {
        if (job.cancelled) {
          job.status = "cancelled";
          job.closeStream();
          return;
        }
        const chunk = job.chunks[idx];
        const reqBody = buildSpeechPayload(job.params, chunk.text);
        const rawBytes = await remoteBinary(`${baseUrl}/v1/audio/speech`, reqBody, headers);
        if (job.cancelled) {
          job.status = "cancelled";
          job.closeStream();
          return;
        }

        let pcm = extractPcmIfWav(rawBytes);
        pcm = cleanPcmChunk(pcm, true);

        if (pcm.length > 0) {
          allPcmParts.push(pcm);
          job.pushPcm(pcm);
        }
        if (silencePcm.length > 0 && idx < job.chunks.length - 1) {
          const gap = chunk.paragraphBreakAfter
            ? silencePcm
            : silencePcm.subarray(0, (silencePcm.length >> 1) & ~1);
          if (gap.length > 0) {
            allPcmParts.push(gap);
            job.pushPcm(gap);
          }
        }
        job.doneChunks = idx + 1;
      }

      const totalPcmLen = allPcmParts.reduce((acc, p) => acc + p.length, 0);
      const mergedPcm = new Uint8Array(totalPcmLen);
      let cursor = 0;
      for (const part of allPcmParts) {
        mergedPcm.set(part, cursor);
        cursor += part.length;
      }

      const wavBytes = encodeWav(mergedPcm);
      const durationS = Number((totalPcmLen / 2 / SAMPLE_RATE).toFixed(2));
      const elapsedS = Number(((performance.now() - startTs) / 1000).toFixed(2));
      const existing = await ensureOutputsIndex();
      const filename = makeShortFilename(job.params.voice, existing);
      const saved = await saveTakeToDevice(filename, wavBytes, {
        voice: job.params.voice,
        duration_s: durationS,
        elapsed_s: elapsedS,
      });

      job.status = "done";
      job.filename = filename;
      job.audioUrl = saved.audio_url;
      job.downloadUrl = saved.download_url;
      job.durationS = durationS;
      job.elapsedS = elapsedS;
      job.sizeBytes = wavBytes.length;
      job.closeStream();
    } catch (err) {
      job.status = job.cancelled ? "cancelled" : "error";
      job.error = err?.message || String(err);
      job.closeStream();
    }
  }

  function createJob(params, baseUrl, apiKey) {
    const jobId = `mob_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
    const chunks = splitScriptIntoChunks(params.text, params.max_chars || 1200);
    let controllerRef = null;
    const pendingPcm = [];
    let streamClosed = false;

    const stream = new ReadableStream({
      start(controller) {
        controllerRef = controller;
        while (pendingPcm.length > 0) {
          controller.enqueue(pendingPcm.shift());
        }
        if (streamClosed) {
          controller.close();
        }
      },
      cancel() {
        streamClosed = true;
        job.cancelled = true;
      },
    });

    const job = {
      jobId,
      baseUrl,
      apiKey,
      params,
      chunks,
      doneChunks: 0,
      totalChunks: chunks.length,
      status: "running",
      cancelled: false,
      error: null,
      filename: null,
      audioUrl: null,
      downloadUrl: null,
      durationS: 0,
      elapsedS: 0,
      sizeBytes: 0,
      stream,
      pushPcm(chunk) {
        if (streamClosed) return;
        if (controllerRef) {
          controllerRef.enqueue(chunk);
        } else {
          pendingPcm.push(chunk);
        }
      },
      closeStream() {
        if (streamClosed) return;
        streamClosed = true;
        if (controllerRef) {
          try {
            controllerRef.close();
          } catch (_e) {}
        }
      },
    };
    jobs.set(jobId, job);
    runSynthesisJob(job);
    return job;
  }

  async function parseRequestJson(init) {
    if (!init || !init.body) return {};
    if (typeof init.body === "string") return JSON.parse(init.body);
    return init.body;
  }

  function resolveUrlAndKey(payload) {
    const raw = payload?.url || payload?.base_url || localStorage.getItem(STORAGE_BASE_URL_KEY) || "";
    const baseUrl = normalizeBaseUrl(raw);
    if (!baseUrl) {
      throw new Error("Server URL not connected yet. Open Settings / Connect first.");
    }
    const apiKey = String(
      payload?.api_key ?? localStorage.getItem(STORAGE_API_KEY_KEY) ?? ""
    ).trim();
    return { baseUrl, apiKey };
  }

  async function handleApiFetch(pathname, init) {
    const method = String(init?.method || "GET").toUpperCase();

    if (pathname === "/api/connect" && method === "POST") {
      try {
        const body = await parseRequestJson(init);
        const rawUrl = body.url || body.base_url || "";
        const apiKey = String(body.api_key || "").trim();
        const baseUrl = normalizeBaseUrl(rawUrl);
        if (!baseUrl) {
          return jsonResponse({ ok: false, error: "Endpoint URL is required." }, 400);
        }
        const headers = buildAuthHeaders(apiKey);
        const health = await remoteJson(`${baseUrl}/health`, { headers });
        let voices = [];
        try {
          const voicesResp = await remoteJson(`${baseUrl}/v1/voices`, { headers });
          voices = Array.isArray(voicesResp) ? voicesResp : voicesResp?.voices || [];
        } catch (_vErr) {
          voices = [];
        }
        localStorage.setItem(STORAGE_BASE_URL_KEY, baseUrl);
        localStorage.setItem(STORAGE_API_KEY_KEY, apiKey);
        return jsonResponse({ ok: true, base_url: baseUrl, health, voices });
      } catch (err) {
        return jsonResponse({ ok: false, error: err?.message || "Connection failed" }, 502);
      }
    }

    if (pathname === "/api/clone-voice" && method === "POST") {
      try {
        const body = await parseRequestJson(init);
        const { baseUrl, apiKey } = resolveUrlAndKey(body);
        const voiceId = String(body.voice_id || "").trim().replace(/\s+/g, "_");
        const refAudioB64 = String(body.ref_audio_b64 || "").trim();
        const refText = String(body.ref_text || "").trim();
        const mode = String(body.mode || "icl_spk").trim().toLowerCase();
        if (!voiceId || !refAudioB64) {
          return jsonResponse(
            { ok: false, error: "Voice name and reference audio are required." },
            400
          );
        }
        const payload = {
          voice_id: voiceId,
          ref_audio_b64: refAudioB64,
          lang: body.lang || "bn",
          mode: ["icl_spk", "icl", "spk"].includes(mode) ? mode : "icl_spk",
          replace: body.replace !== undefined ? Boolean(body.replace) : true,
        };
        if (refText) {
          payload.ref_text = refText;
        }
        const data = await remoteJson(`${baseUrl}/v1/voices`, {
          method: "POST",
          headers: buildAuthHeaders(apiKey, { "Content-Type": "application/json" }),
          data: payload,
        });
        return jsonResponse({ ok: true, voice_id: voiceId, voice: data });
      } catch (err) {
        return jsonResponse({ ok: false, error: err?.message || "Voice clone failed" }, 502);
      }
    }

    if (pathname === "/api/preview-voice" && method === "POST") {
      try {
        const body = await parseRequestJson(init);
        const { baseUrl, apiKey } = resolveUrlAndKey(body);
        const langRaw = String(body.lang || body.language || "bn").trim().toLowerCase();
        const langKey = Object.prototype.hasOwnProperty.call(PREVIEW_SAMPLES, langRaw)
          ? langRaw
          : "bn";
        const rawBytes = await remoteBinary(
          `${baseUrl}/v1/audio/speech`,
          {
            model: "maya3",
            input: PREVIEW_SAMPLES[langKey],
            voice: body.voice || "anirban",
            response_format: "pcm",
            normalize: true,
            language: langKey,
            seed: 42,
            temperature: 0.85,
            top_p: 0.95,
            repetition_penalty: 0.8,
          },
          buildAuthHeaders(apiKey)
        );
        const pcm = cleanPcmChunk(extractPcmIfWav(rawBytes), true);
        const wavBytes = encodeWav(pcm);
        return new Response(wavBytes, {
          status: 200,
          headers: { "Content-Type": "audio/wav" },
        });
      } catch (err) {
        return jsonResponse({ ok: false, error: err?.message || "Preview failed" }, 502);
      }
    }

    if (pathname === "/api/generate" && method === "POST") {
      try {
        const body = await parseRequestJson(init);
        const { baseUrl, apiKey } = resolveUrlAndKey(body);
        if (!String(body.text || "").trim()) {
          return jsonResponse({ ok: false, error: "Please enter some text to synthesize." }, 400);
        }
        const job = createJob(body, baseUrl, apiKey);
        return jsonResponse({ ok: true, job_id: job.jobId }, 202);
      } catch (err) {
        return jsonResponse({ ok: false, error: err?.message || "Generate failed" }, 400);
      }
    }

    const jobMatch = pathname.match(/^\/api\/jobs\/([^/]+)(?:\/(stream|cancel))?$/);
    if (jobMatch) {
      const job = jobs.get(decodeURIComponent(jobMatch[1]));
      if (!job) return jsonResponse({ ok: false, error: "Job not found" }, 404);
      const sub = jobMatch[2];
      if (!sub && method === "GET") {
        return jsonResponse({
          job_id: job.jobId,
          status: job.status,
          done_chunks: job.doneChunks,
          total_chunks: job.totalChunks,
          error: job.error,
          audio_url: job.audioUrl,
          download_url: job.downloadUrl,
          filename: job.filename,
          duration_s: job.durationS,
          elapsed_s: job.elapsedS,
          size_bytes: job.sizeBytes,
        });
      }
      if (sub === "stream" && method === "GET") {
        return new Response(job.stream, {
          status: 200,
          headers: {
            "Content-Type": "application/octet-stream",
            "X-Sample-Rate": String(SAMPLE_RATE),
          },
        });
      }
      if (sub === "cancel" && method === "POST") {
        job.cancelled = true;
        job.status = "cancelled";
        job.closeStream();
        return jsonResponse({ ok: true, status: "cancelled" });
      }
    }

    if (pathname === "/api/outputs" && method === "GET") {
      const list = await ensureOutputsIndex();
      let totalSize = 0;
      const hydrated = [];
      for (const item of list) {
        const blobUrl = await getTakeBlobUrl(item.filename);
        if (!blobUrl) continue;
        totalSize += item.size_bytes || 0;
        hydrated.push(
          Object.assign({}, item, {
            audio_url: blobUrl,
            url: blobUrl,
            download_url: `/api/audio/${encodeURIComponent(item.filename)}?download=1`,
            created_at: item.created_at || formatTimestamp(new Date()),
          })
        );
      }
      if (hydrated.length !== list.length) {
        outputsIndex = hydrated;
        await saveOutputsIndex();
      }
      return jsonResponse({ outputs: hydrated, total_size_bytes: totalSize });
    }

    if (pathname === "/api/outputs/clear" && method === "POST") {
      const list = await ensureOutputsIndex();
      const { Filesystem } = getPlugins();
      let freed = 0;
      for (const item of list) {
        freed += item.size_bytes || 0;
        const oldBlob = blobCache.get(item.filename);
        if (oldBlob) {
          URL.revokeObjectURL(oldBlob);
          blobCache.delete(item.filename);
        }
        if (Filesystem) {
          try {
            await Filesystem.deleteFile({
              path: `${OUTPUTS_DIR}/${item.filename}`,
              directory: "DATA",
            });
          } catch (_e) {}
        }
      }
      const count = list.length;
      outputsIndex = [];
      await saveOutputsIndex();
      return jsonResponse({ ok: true, deleted_count: count, freed_bytes: freed });
    }

    const audioMatch = pathname.match(/^\/api\/audio\/([^/]+?)(?:\/(delete))?$/);
    if (audioMatch) {
      const filename = decodeURIComponent(audioMatch[1]);
      const action = audioMatch[2];
      if (!action && method === "GET") {
        const bytes = await readTakeBytes(filename);
        if (!bytes) return jsonResponse({ error: "Not found" }, 404);
        return new Response(bytes, {
          status: 200,
          headers: { "Content-Type": "audio/wav" },
        });
      }
      if ((action === "delete" && method === "POST") || (!action && method === "DELETE")) {
        const list = await ensureOutputsIndex();
        const target = list.find((x) => x.filename === filename);
        const freed = target?.size_bytes || 0;
        const oldBlob = blobCache.get(filename);
        if (oldBlob) {
          URL.revokeObjectURL(oldBlob);
          blobCache.delete(filename);
        }
        const { Filesystem } = getPlugins();
        if (Filesystem) {
          try {
            await Filesystem.deleteFile({
              path: `${OUTPUTS_DIR}/${filename}`,
              directory: "DATA",
            });
          } catch (_e) {}
        }
        outputsIndex = list.filter((x) => x.filename !== filename);
        await saveOutputsIndex();
        return jsonResponse({ ok: true, deleted: filename, freed_bytes: freed });
      }
    }

    return null;
  }

  window.fetch = async function (input, init) {
    const rawUrl = typeof input === "string" ? input : input?.url || "";
    try {
      const parsed = new URL(rawUrl, window.location.origin);
      if (parsed.origin === window.location.origin && parsed.pathname.startsWith("/api/")) {
        const handled = await handleApiFetch(parsed.pathname, init);
        if (handled) return handled;
      }
    } catch (_err) {}
    return upstreamFetch(input, init);
  };

  const origSrcDesc = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, "src");
  if (origSrcDesc && typeof origSrcDesc.set === "function") {
    Object.defineProperty(HTMLMediaElement.prototype, "src", {
      configurable: true,
      enumerable: origSrcDesc.enumerable,
      get: origSrcDesc.get,
      set(val) {
        const strVal = String(val || "");
        const m = strVal.match(/\/api\/audio\/([^/?#]+)/);
        if (m) {
          const fname = decodeURIComponent(m[1]);
          const cached = blobCache.get(fname);
          if (cached) {
            return origSrcDesc.set.call(this, cached);
          }
          getTakeBlobUrl(fname).then((blobUrl) => {
            if (blobUrl) {
              origSrcDesc.set.call(this, blobUrl);
            }
          });
          return;
        }
        return origSrcDesc.set.call(this, val);
      },
    });
  }

  window.CircleMobileBridge = {
    async saveWav(filename) {
      const cleanName = decodeURIComponent(
        String(filename || "take.wav").split("?")[0].split("/").pop() || "take.wav"
      );
      const bytes = await readTakeBytes(cleanName);
      if (!bytes) {
        return { ok: false, error: "File not found on device" };
      }
      const { Filesystem, Share } = getPlugins();
      const b64 = uint8ToBase64(bytes);
      let shareUri = null;
      let savedLocation = "";

      if (Filesystem) {
        try {
          const docRes = await Filesystem.writeFile({
            path: `Circle Studio/${cleanName}`,
            data: b64,
            directory: "DOCUMENTS",
            recursive: true,
          });
          shareUri = docRes.uri;
          savedLocation = `Documents/Circle Studio/${cleanName}`;
        } catch (_err) {
          const cacheRes = await Filesystem.writeFile({
            path: cleanName,
            data: b64,
            directory: "CACHE",
            recursive: true,
          });
          shareUri = cacheRes.uri;
          savedLocation = cleanName;
        }
      }

      if (Share && shareUri) {
        try {
          await Share.share({
            title: cleanName,
            text: "Circle Studio Audio",
            url: shareUri,
            dialogTitle: "Save or Share Audio",
          });
        } catch (_cancelErr) {}
      }
      return { ok: true, saved_path: savedLocation || cleanName };
    },
  };

  document.addEventListener("DOMContentLoaded", () => {
    ensureOutputsIndex().then(async (list) => {
      for (const item of list) {
        await getTakeBlobUrl(item.filename);
      }
    });
  });
})();
