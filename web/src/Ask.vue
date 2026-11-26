<script setup lang="ts">
import { nextTick, ref } from 'vue';
import { api, type Answer } from './api';
import AnswerCard from './AnswerCard.vue';

const turns = ref<Answer[]>([]);
const q = ref('');
const busy = ref(false);
const err = ref('');
const conv = ref<string | undefined>();
const samples = [
  'How many runs did Virat Kohli score in IPL 2016?',
  'Who took the most wickets in IPL 2021?',
  'How many times has Rashid Khan dismissed Virat Kohli?',
  "What was Heinrich Klaasen's strike rate in the death overs in IPL 2024?",
  'IPL 2023-ல் சுப்மன் கில் எத்தனை ரன்கள் எடுத்தார்?',
  'How did Kohli do against left-arm spin?',
];

async function send(text?: string) {
  const question = (text ?? q.value).trim();
  if (!question || busy.value) return;
  busy.value = true; err.value = ''; q.value = '';
  try {
    const a = await api.ask(question, conv.value);
    conv.value = a.conversation_id;
    turns.value.push(a);
    await nextTick();
    window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' });
  } catch (e) {
    err.value = (e as Error).message; q.value = question;
  } finally { busy.value = false; }
}

function reset() { turns.value = []; conv.value = undefined; }
</script>

<template>
  <section v-if="!turns.length" class="intro">
    <p>Ask about any batter, bowler, team or venue in 23,000+ matches. Follow-ups work ("and in 2019?"). Tamil works too.</p>
    <div class="samples">
      <button v-for="s in samples" :key="s" @click="send(s)" :disabled="busy">{{ s }}</button>
    </div>
  </section>

  <AnswerCard v-for="t in turns" :key="t.trace_id" :a="t" />

  <p v-if="busy" class="thinking">Looking it up...</p>
  <p v-if="err" class="err">{{ err }}</p>

  <form class="ask" @submit.prevent="send()">
    <input v-model="q" :disabled="busy" maxlength="500" placeholder="Ask a cricket question" aria-label="Question" />
    <button type="submit" :disabled="busy || !q.trim()">Ask</button>
    <button v-if="turns.length" type="button" class="ghost" @click="reset">New chat</button>
  </form>
</template>

<style scoped>
.intro p { color: var(--muted); margin: 4px 0 12px; }
.samples { display: flex; flex-wrap: wrap; gap: 8px; }
.samples button { border: 1px solid var(--line); background: var(--panel); color: var(--ink); padding: 8px 12px;
                  border-radius: var(--radius); text-align: left; font-size: 14px; }
.samples button:hover { border-color: var(--accent); }
.thinking { color: var(--muted); }
.err { color: var(--warn); }
.ask { position: sticky; bottom: 0; display: flex; gap: 8px; padding: 12px 0; background: var(--bg); }
.ask input { flex: 1; min-width: 0; padding: 11px 12px; border: 1px solid var(--line); border-radius: var(--radius);
             background: var(--panel); color: var(--ink); font: inherit; }
.ask button { border: 0; background: var(--accent); color: var(--panel); padding: 0 16px; border-radius: var(--radius); }
.ask button.ghost { background: transparent; border: 1px solid var(--line); color: var(--ink); }
.ask button:disabled { opacity: 0.5; cursor: default; }
</style>
