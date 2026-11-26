<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { api, type Stats } from './api';

const live = ref<Stats | null>(null);
const offline = ref<any>(null);
const hours = ref(24);
const err = ref('');

async function load() {
  err.value = '';
  try { [live.value, offline.value] = await Promise.all([api.stats(hours.value), api.evals()]); }
  catch (e) { err.value = (e as Error).message; }
}
onMounted(load);
const pct = (v: number | null | undefined) => (v === null || v === undefined ? '-' : `${(v * 100).toFixed(1)}%`);
</script>

<template>
  <h2>Live traffic</h2>
  <p class="muted">
    Last
    <select v-model.number="hours" @change="load"><option :value="1">hour</option><option :value="24">24 hours</option><option :value="168">7 days</option></select>
  </p>
  <p v-if="err" class="err">{{ err }}</p>
  <div v-if="live" class="tiles">
    <div><b>{{ live.questions }}</b><span>questions</span></div>
    <div><b>{{ pct(live.grounded_rate) }}</b><span>answers fully checked</span></div>
    <div><b>{{ pct(live.thumbs_down_rate) }}</b><span>marked wrong</span></div>
    <div><b>{{ live.inr_per_question?.toFixed(3) ?? '-' }}</b><span>INR per question</span></div>
    <div><b>{{ live.latency_ms.p50 ? (live.latency_ms.p50 / 1000).toFixed(1) + ' s' : '-' }}</b><span>median wait</span></div>
    <div><b>{{ live.latency_ms.p95 ? (live.latency_ms.p95 / 1000).toFixed(1) + ' s' : '-' }}</b><span>p95 wait</span></div>
  </div>
  <p v-if="live" class="muted">
    answers {{ live.by_kind.answer }} · clarify {{ live.by_kind.clarify }} · refused {{ live.by_kind.refuse }} · errors {{ live.by_kind.error }}
  </p>

  <h2>Offline eval (golden set)</h2>
  <div v-if="offline" class="tiles">
    <div><b>{{ pct(offline.accuracy) }}</b><span>{{ offline.cases }} cases</span></div>
    <div><b>{{ pct(offline.answerable_accuracy) }}</b><span>answerable right</span></div>
    <div><b>{{ pct(offline.refuse?.recall) }}</b><span>refused when it should</span></div>
    <div><b>{{ pct(offline.grounded_rate) }}</b><span>grounded</span></div>
    <div><b>{{ offline.inr_per_question?.toFixed(3) }}</b><span>INR per question</span></div>
  </div>
  <p v-if="offline" class="muted">{{ offline.model }} · {{ offline.at }}</p>
  <table v-if="offline">
    <thead><tr><th>category</th><th>cases</th><th>accuracy</th></tr></thead>
    <tbody><tr v-for="(v, k) in offline.by_category" :key="k"><td>{{ k }}</td><td>{{ v.n }}</td><td>{{ pct(v.accuracy) }}</td></tr></tbody>
  </table>
  <p v-else class="muted">No eval results yet.</p>
</template>

<style scoped>
h2 { font-size: 16px; margin: 18px 0 6px; }
.tiles { display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); gap: 8px; }
.tiles div { background: var(--panel); border: 1px solid var(--line); border-radius: var(--radius); padding: 10px 12px; }
.tiles b { display: block; font-size: 20px; }
.tiles span { color: var(--muted); font-size: 12px; }
.muted { color: var(--muted); font-size: 13px; }
.err { color: var(--warn); }
select { font: inherit; background: var(--panel); color: var(--ink); border: 1px solid var(--line); border-radius: 6px; }
table { border-collapse: collapse; margin-top: 8px; font-size: 14px; }
th, td { border-bottom: 1px solid var(--line); padding: 4px 18px 4px 0; text-align: left; }
th { color: var(--muted); font-weight: 500; }
</style>
