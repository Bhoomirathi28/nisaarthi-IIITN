// Feedback and quick reports made offline wait here and are sent when the internet returns.
import { api } from "../api";
import { load, save } from "./native";

const KEY = "outbox";
const MAX_ITEMS = 50;

export async function send(kind, body) {
  try {
    await (kind === "feedback" ? api.feedback(body) : api.report(body));
    return "sent";
  } catch (e) {
    // 4xx (bad input, daily limit) will never succeed later, so it is not queued
    if (/HTTP 4\d\d/.test(String(e?.message)) && !/HTTP 401/.test(String(e?.message))) return "rejected";
    const box = await load(KEY, []);
    box.push({ kind, body, at: new Date().toISOString() });
    await save(KEY, box.slice(-MAX_ITEMS));
    return "queued";
  }
}

export async function flush() {
  const box = await load(KEY, []);
  if (!box.length) return 0;
  const left = [];
  for (const item of box) {
    try {
      await (item.kind === "feedback" ? api.feedback(item.body) : api.report(item.body));
    } catch (e) {
      if (!/HTTP 4\d\d/.test(String(e?.message)) || /HTTP 401/.test(String(e?.message))) left.push(item);
    }
  }
  await save(KEY, left);
  return box.length - left.length;
}
