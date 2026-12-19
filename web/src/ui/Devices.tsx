import React, { useEffect, useState } from "react";
import type { CallController, CallState } from "../lib/call";
import { FILE_MIC, SYNTH_CAMERA, listDevices, outputSelectionSupported, unlockDeviceLabels } from "../lib/devices";

export type DevChoice = { camDevice: string; micDevice: string; outDevice: string; micFile: File | null };

export function DeviceForm({ value, onChange, testSources }: { value: DevChoice; onChange: (v: DevChoice) => void; testSources: boolean }) {
  const [lists, setLists] = useState<{ cameras: MediaDeviceInfo[]; mics: MediaDeviceInfo[]; outputs: MediaDeviceInfo[] }>({ cameras: [], mics: [], outputs: [] });
  const [err, setErr] = useState("");
  const refresh = () => listDevices().then(setLists).catch(() => {});
  useEffect(() => {
    refresh();
    navigator.mediaDevices?.addEventListener?.("devicechange", refresh);
    return () => navigator.mediaDevices?.removeEventListener?.("devicechange", refresh);
  }, []);
  const labelsHidden = lists.cameras.concat(lists.mics).some((d) => !d.label);
  const sink = outputSelectionSupported();
  return (
    <div className="devform">
      {labelsHidden && (
        <p className="muted">
          Названия устройств появятся после разрешения доступа.{" "}
          <button className="link" onClick={() => unlockDeviceLabels().then(refresh).catch((e) => setErr("Доступ не предоставлен: " + (e?.message || e)))}>
            Показать устройства</button>
        </p>
      )}
      {err && <p className="err">{err}</p>}
      <label>Камера
        <select value={value.camDevice} onChange={(e) => onChange({ ...value, camDevice: e.target.value })}>
          <option value="">Камера по умолчанию</option>
          {lists.cameras.map((d, i) => <option key={d.deviceId || i} value={d.deviceId}>{d.label || `Камера ${i + 1}`}</option>)}
          {testSources && <option value={SYNTH_CAMERA}>Тестовая камера (синтетическая)</option>}
        </select>
      </label>
      <label>Микрофон
        <select value={value.micDevice} onChange={(e) => onChange({ ...value, micDevice: e.target.value })}>
          <option value="">Микрофон по умолчанию</option>
          {lists.mics.map((d, i) => <option key={d.deviceId || i} value={d.deviceId}>{d.label || `Микрофон ${i + 1}`}</option>)}
          {testSources && <option value={FILE_MIC}>Тестовая дорожка из файла WAV</option>}
        </select>
      </label>
      {value.micDevice === FILE_MIC && (
        <label>Файл тестовой дорожки
          <input type="file" accept="audio/wav,audio/*" onChange={(e) => onChange({ ...value, micFile: e.target.files?.[0] || null })} />
        </label>
      )}
      <label>Вывод звука
        {sink ? (
          <select value={value.outDevice} onChange={(e) => onChange({ ...value, outDevice: e.target.value })}>
            <option value="">Системное устройство</option>
            {lists.outputs.map((d, i) => <option key={d.deviceId || i} value={d.deviceId}>{d.label || `Устройство ${i + 1}`}</option>)}
          </select>
        ) : <span className="muted">Браузер не поддерживает выбор: используется системное устройство вывода</span>}
      </label>
      <p className="muted">При входе камера и микрофон выключены. Включите их кнопками под видео.</p>
    </div>
  );
}

export function DevicePicker({ c, s }: { c: CallController; s: CallState }) {
  return (
    <DeviceForm value={{ camDevice: s.camDevice, micDevice: s.micDevice, outDevice: s.outDevice, micFile: s.micFile }}
      testSources={s.testSources}
      onChange={(v) => {
        if (v.micFile !== s.micFile) c.set({ micFile: v.micFile });
        if (v.camDevice !== s.camDevice) c.setDevice("camDevice", v.camDevice);
        if (v.micDevice !== s.micDevice) c.setDevice("micDevice", v.micDevice);
        if (v.outDevice !== s.outDevice) c.setDevice("outDevice", v.outDevice);
      }} />
  );
}
