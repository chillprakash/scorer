<script setup lang="ts">
import { ref } from 'vue';
import Ask from './Ask.vue';
import Dashboard from './Dashboard.vue';

const tab = ref<'ask' | 'dashboard'>('ask');
</script>

<template>
  <header>
    <div class="brand"><strong>Scorer</strong><span>every number links to the query behind it</span></div>
    <nav>
      <button :class="{ on: tab === 'ask' }" @click="tab = 'ask'">Ask</button>
      <button :class="{ on: tab === 'dashboard' }" @click="tab = 'dashboard'">Dashboard</button>
    </nav>
  </header>
  <main>
    <Ask v-if="tab === 'ask'" />
    <Dashboard v-else />
  </main>
  <footer>
    Data: <a href="https://cricsheet.org" target="_blank" rel="noopener">Cricsheet</a> ball-by-ball match data,
    under the <a href="https://opendatacommons.org/licenses/by/1-0/" target="_blank" rel="noopener">Open Data Commons Attribution License</a>.
    Matches involving the Afghanistan men's team are withheld by Cricsheet.
  </footer>
</template>

<style scoped>
header { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap;
         padding: 14px 16px; border-bottom: 1px solid var(--line); background: var(--panel); }
.brand { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.brand strong { font-size: 18px; }
.brand span { color: var(--muted); font-size: 13px; }
nav { display: flex; gap: 6px; }
nav button { border: 1px solid var(--line); background: transparent; color: var(--ink); padding: 6px 12px; border-radius: 999px; }
nav button.on { background: var(--accent); border-color: var(--accent); color: var(--panel); }
main { max-width: 880px; margin: 0 auto; padding: 16px; }
footer { max-width: 880px; margin: 24px auto; padding: 0 16px 24px; color: var(--muted); font-size: 12px; }
footer a { color: inherit; }
</style>
