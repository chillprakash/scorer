<script setup lang="ts">
import { computed, ref } from 'vue';
import { api, type Answer, type Evidence } from './api';

const props = defineProps<{ a: Answer }>();
const open = ref<string | null>(null);
const showTrace = ref(false);
const rated = ref<'up' | 'down' | null>(null);

// Split the answer into text and [r3]-style refs so each ref becomes a button.
const parts = computed(() => {
  const out: { text?: string; refs?: string[] }[] = [];
  let last = 0;
  for (const m of props.a.text.matchAll(/\[(r\d+(?:\s*,\s*r\d+)*)\]/g)) {
    out.push({ text: props.a.text.slice(last, m.index) });
    out.push({ refs: m[1].split(/\s*,\s*/) });
    last = (m.index ?? 0) + m[0].length;
  }
  out.push({ text: props.a.text.slice(last) });
  return out;
});
const byRef = computed(() => Object.fromEntries(props.a.evidence.map((e) => [e.ref, e])) as Record<string, Evidence>);
const shown = computed(() => (open.value ? byRef.value[open.value] : null));
const label = { answer: '', clarify: 'Which one?', refuse: 'Not in the data', error: 'Error' } as const;

async function rate(r: 'up' | 'down') {
  if (rated.value) return;
  rated.value = r;
  await api.feedback(props.a.trace_id, r).catch(() => (rated.value = null));
}
const cell = (v: unknown) => (v === null || v === undefined ? '' : Array.isArray(v) ? v.join(', ') : String(v));
</script>

<template>
  <article>
    <p class="q">{{ a.question }}</p>
    <div class="card" :class="a.kind">
      <span v-if="label[a.kind]" class="kind">{{ label[a.kind] }}</span>
      <p class="text">
        <template v-for="(p, i) in parts" :key="i">
          <span v-if="p.text" class="prose">{{ p.text }}</span>
          <button v-for="r in p.refs ?? []" :key="r" class="ref" :class="{ on: open === r }" :disabled="!byRef[r]"
                  @click="open = open === r ? null : r" :title="byRef[r] ? 'Show the ' + byRef[r].tool + ' result' : 'unknown ref'">{{ r }}</button>
        </template>
      </p>

      <div v-if="shown" class="evidence">
        <div class="ev-head">{{ shown.ref }} · {{ shown.tool }}</div>
        <pre v-if="shown.sql">{{ shown.sql }}</pre>
        <p v-if="shown.error" class="err">{{ shown.error }}</p>
        <div v-if="shown.columns && shown.rows" class="table-wrap">
          <table>
            <thead><tr><th v-for="c in shown.columns" :key="c">{{ c }}</th></tr></thead>
            <tbody><tr v-for="(row, i) in shown.rows.slice(0, 25)" :key="i"><td v-for="(v, j) in row" :key="j">{{ cell(v) }}</td></tr></tbody>
          </table>
          <p v-if="shown.rows.length > 25" class="muted">{{ shown.rows.length - 25 }} more rows</p>
        </div>
      </div>

      <div class="meta">
        <span :class="a.grounded ? 'ok' : 'bad'">{{ a.grounded ? 'every number checked' : 'some numbers could not be checked' }}</span>
        <span>{{ (a.usage.ms / 1000).toFixed(1) }} s</span>
        <span>INR {{ a.usage.inr.toFixed(2) }}</span>
        <button class="link" @click="showTrace = !showTrace">{{ showTrace ? 'hide' : 'show' }} steps ({{ a.evidence.length }})</button>
        <span class="rate">
          <button :class="{ on: rated === 'up' }" :disabled="!!rated" @click="rate('up')" aria-label="Good answer">Good</button>
          <button :class="{ on: rated === 'down' }" :disabled="!!rated" @click="rate('down')" aria-label="Bad answer">Wrong</button>
        </span>
      </div>
      <ol v-if="showTrace" class="trace">
        <li v-for="e in a.evidence" :key="e.ref"><code>{{ e.ref }}</code> {{ e.tool }}<span v-if="e.error" class="err"> · {{ e.error }}</span></li>
        <li class="muted">{{ a.usage.llm_calls }} model calls · {{ a.usage.input_tokens.toLocaleString() }} tokens in · {{ a.usage.output_tokens }} out · {{ a.model }}</li>
      </ol>
    </div>
  </article>
</template>

<style scoped>
article { margin: 18px 0; }
.q { margin: 0 0 6px auto; width: fit-content; max-width: 85%; background: var(--accent-soft); padding: 8px 12px; border-radius: var(--radius); }
.card { background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius); padding: 12px 14px; }
.card.refuse, .card.clarify { border-color: var(--warn); }
.kind { display: inline-block; font-size: 12px; color: var(--warn); background: var(--warn-soft); padding: 2px 8px; border-radius: 999px; margin-bottom: 6px; }
.text { margin: 0; line-height: 1.6; white-space: pre-wrap; overflow-wrap: anywhere; }
.ref { border: 1px solid var(--accent); background: transparent; color: var(--accent); font-size: 11px; padding: 0 5px;
       margin: 0 2px; border-radius: 5px; vertical-align: 1px; }
.ref.on { background: var(--accent); color: var(--panel); }
.evidence { margin-top: 10px; border-top: 1px dashed var(--line); padding-top: 8px; }
.ev-head { font-size: 12px; color: var(--muted); margin-bottom: 6px; }
pre { background: var(--code); padding: 10px; border-radius: 8px; white-space: pre-wrap; overflow-wrap: anywhere; margin: 0 0 8px; }
.table-wrap { overflow-x: auto; }
table { border-collapse: collapse; font-size: 13px; }
th, td { border-bottom: 1px solid var(--line); padding: 4px 10px 4px 0; text-align: left; white-space: nowrap; }
th { color: var(--muted); font-weight: 500; }
.meta { display: flex; flex-wrap: wrap; gap: 6px 14px; align-items: center; margin-top: 10px; font-size: 12px; color: var(--muted); }
.ok { color: var(--accent); } .bad, .err { color: var(--warn); }
.link { border: 0; background: none; color: var(--muted); text-decoration: underline; padding: 0; font-size: 12px; }
.rate { margin-left: auto; display: flex; gap: 4px; }
.rate button { border: 1px solid var(--line); background: transparent; color: var(--muted); font-size: 12px; padding: 2px 8px; border-radius: 999px; }
.rate button.on { border-color: var(--accent); color: var(--accent); }
.trace { margin: 8px 0 0; padding-left: 18px; font-size: 13px; }
.muted { color: var(--muted); }
</style>
