<script setup>
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref } from 'vue';

const LightArmPreview = defineAsyncComponent(() => import('./LightArmPreview.vue'));

defineProps({
  overallStateLabel: { type: String, required: true },
  overallStateTone: { type: String, required: true },
  primaryPrompt: { type: String, required: true },
  primaryPromptDetail: { type: String, required: true },
  heroMetrics: { type: Array, required: true },
  drawerOpen: { type: Boolean, required: true },
});

const emit = defineEmits(['toggle-drawer', 'start-runtime', 'enter-workspace']);

const currentTime = ref(new Date());
let timerId = null;

const heroPreviewPose = computed(() => {
  const seconds = currentTime.value.getSeconds() + currentTime.value.getMilliseconds() / 1000;
  return {
    id: 'hero-live-preview',
    name: 'live_command_pose',
    durationMs: 1200,
    joints: {
      shoulder_panDeg: Math.sin(seconds * 0.42) * 32,
      shoulder_liftDeg: -18 + Math.sin(seconds * 0.32) * 16,
      elbow_flexDeg: 34 + Math.cos(seconds * 0.38) * 22,
      wrist_flexDeg: -16 + Math.sin(seconds * 0.52) * 26,
      wrist_rollDeg: Math.cos(seconds * 0.48) * 42,
      gripper: 0.48 + (Math.sin(seconds * 0.72) + 1) * 0.22,
    },
  };
});

onMounted(() => {
  timerId = window.setInterval(() => {
    currentTime.value = new Date();
  }, 1000);
});

onBeforeUnmount(() => {
  if (timerId) {
    window.clearInterval(timerId);
    timerId = null;
  }
});
</script>

<template>
  <section class="figmake-hero-stack fade-up fade-up-1">
    <div class="panel figmake-hero-panel">
      <div class="figmake-hero-copy">
        <div class="figmake-mission-line">
          <span class="status-led" :class="overallStateTone" />
          <strong>SO-ARM101 · 6-DOF WORKCELL</strong>
          <span class="mission-state-pill" :class="overallStateTone">{{ overallStateLabel }}</span>
        </div>
        <h2>{{ primaryPrompt }}</h2>
        <p>{{ primaryPromptDetail }}</p>

        <div class="figmake-hero-actions">
          <button class="btn-primary" :disabled="overallStateTone === 'tone-ready'" @click="emit('start-runtime')">启动运行底座</button>
          <button class="btn-secondary" @click="emit('enter-workspace')">进入六轴工作台</button>
          <button class="btn-ghost" @click="emit('toggle-drawer')">{{ drawerOpen ? '收起系统抽屉' : '系统维护' }}</button>
        </div>

        <div class="figmake-metrics-row">
          <article v-for="(item, index) in heroMetrics" :key="item.label" class="panel-flat figmake-metric-card" :class="item.tone">
            <header>
              <span>{{ item.label }}</span>
              <small>{{ String(index + 1).padStart(2, '0') }}</small>
            </header>
            <strong>{{ item.value }}</strong>
            <div class="figmake-progress">
              <div class="prog-bar" :style="{ width: `${item.progress ?? 0}%` }" />
            </div>
            <footer>
              <span class="metric-meta">{{ item.meta }}</span>
            </footer>
          </article>
        </div>
      </div>

      <div class="figmake-hero-arm">
        <div class="hero-arm-stage" aria-label="SO101 virtual arm preview">
          <div class="hero-arm-head">
            <span><i class="live-dot" /> 3D KINEMATICS</span>
            <strong>SO-ARM101 · 6-DOF</strong>
          </div>
          <LightArmPreview :pose="heroPreviewPose" />
        </div>
      </div>
    </div>
  </section>
</template>
