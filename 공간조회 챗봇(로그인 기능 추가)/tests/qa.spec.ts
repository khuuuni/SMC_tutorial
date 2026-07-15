/**
 * tests/qa.spec.ts
 * 병원 공간 챗봇 자동 QA
 *
 * 실행:
 *   npx playwright install          # 최초 1회
 *   npm test                        # CLI
 *   npx playwright test --reporter=html && npx playwright show-report
 */
import { test, expect, Page } from '@playwright/test';

const BE          = 'http://127.0.0.1:8000';
const OLLAMA_HOST = '121.138.151.6';

// ── 헬퍼: 모드 전환 ──────────────────────────────────────────────────────
async function activateHarness(page: Page): Promise<void> {
  await page.click('#btn-harness');
  await expect(page.locator('#btn-harness')).toHaveClass(/active/);
  await expect(page.locator('#btn-vibe')).not.toHaveClass(/active/);
}

async function activateVibe(page: Page): Promise<void> {
  await page.click('#btn-vibe');
  await expect(page.locator('#btn-vibe')).toHaveClass(/active/);
  await expect(page.locator('#btn-harness')).not.toHaveClass(/active/);
}

// ── 헬퍼: 질문 전송 → 답변 텍스트 반환 ─────────────────────────────────
// fill() 은 input 이벤트를 발생시키므로 버튼 disabled 해제까지 별도 wait 불필요.
async function ask(
  page: Page,
  question: string,
  responseTimeoutMs = 90_000,
): Promise<string> {
  await page.fill('#chatbot-input', question);
  // #chatbot-answer 가 이전에 visible 이었다면 클릭 즉시 hidden 으로 바뀜 (sendChatbot 동기 처리)
  await page.click('#chatbot-send');
  await page.waitForSelector('#chatbot-answer.visible', { timeout: responseTimeoutMs });
  return (await page.textContent('#chatbot-answer')) ?? '';
}

// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
// ① 헬스 체크 — 백엔드 :8000 /health 정상
// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
test('① /health → {"status":"ok"}', async ({ request }) => {
  const res = await request.get(`${BE}/health`);
  expect(res.ok(), `HTTP ${res.status()}`).toBeTruthy();
  const body = await res.json();
  expect(body.status).toBe('ok');
});

// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
// ② index.html 로드 — 필수 UI·Demo 배지 존재
// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
test('② index.html 로드 — UI 요소·Demo 배지 확인', async ({ page }) => {
  await page.goto('/');

  await expect(page.locator('#chatbot-input'),  '입력 필드').toBeVisible();
  await expect(page.locator('#chatbot-send'),   '보내기 버튼').toBeVisible();
  await expect(page.locator('#btn-harness'),    '하네스 버튼').toBeVisible();
  await expect(page.locator('#btn-vibe'),       '바이브 버튼').toBeVisible();
  await expect(page.locator('#demo-badge'),     'Demo 배지').toBeVisible();
  // 기본 모드는 하네스
  await expect(page.locator('#btn-harness')).toHaveClass(/active/);
  // 빈 입력 → 보내기 버튼 비활성
  await expect(page.locator('#chatbot-send')).toBeDisabled();
});

// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
// ③ 하네스 | "약제부 어디 있어?" → 위치·출처 5초 이내
// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
test('③ 하네스 | "약제부 어디 있어?" — 답변·출처 5 s 이내', async ({ page }) => {
  await page.goto('/');
  await activateHarness(page);

  await page.fill('#chatbot-input', '약제부 어디 있어?');

  const t0 = Date.now();
  await page.click('#chatbot-send');
  // 5,000 ms 이내에 답변이 나타나야 통과
  await page.waitForSelector('#chatbot-answer.visible', { timeout: 5_000 });
  const elapsed = Date.now() - t0;
  console.info(`    ⏱ 응답 소요: ${elapsed} ms`);

  const answer  = (await page.textContent('#chatbot-answer'))  ?? '';
  const sources = (await page.textContent('#chatbot-sources')) ?? '';

  expect(answer,  '답변에 "약제부" 포함').toContain('약제부');
  expect(answer,  '답변에 "본관 2층" 포함').toContain('본관 2층');
  expect(sources.trim(), '출처 칩 표시').not.toBe('');
});

// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
// ④ 하네스 | 집계 — 면적 최대 (기계실 2296)  ← 결정론적 정답
// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
test('④ 하네스 | "면적 가장 큰 공간" — 기계실·2296', async ({ page }) => {
  await page.goto('/');
  await activateHarness(page);

  const answer = await ask(page, '면적이 가장 큰 공간은?');
  expect(answer, '답변에 "기계실" 포함').toContain('기계실');
  expect(answer, '답변에 "2296" 포함').toContain('2296');
});

// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
// ⑤ 하네스 | 집계 — 부서 합 최대 (시설팀 2341)  ← 결정론적 정답
//    시설팀 = 기계실(2296) + 주차관제실(45) = 2341
// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
test('⑤ 하네스 | "면적 합 가장 큰 부서" — 시설팀·2341', async ({ page }) => {
  await page.goto('/');
  await activateHarness(page);

  const answer = await ask(page, '면적 합이 가장 큰 부서는?');
  expect(answer, '답변에 "시설팀" 포함').toContain('시설팀');
  expect(answer, '답변에 "2341" 포함').toContain('2341');
});

// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
// ⑥ 바이브 모드 — 동일 질문, 출처 없음  (하네스와 차이 검증)
// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
test('⑥ 바이브 | "면적 가장 큰 공간" — 출처 칩 없음', async ({ page }) => {
  await page.goto('/');
  await activateVibe(page);

  await ask(page, '면적이 가장 큰 공간은?');

  const sources = (await page.textContent('#chatbot-sources')) ?? '';
  expect(sources.trim(), '바이브 모드에서는 출처 칩이 없어야 함').toBe('');
});

// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
// ⑦ 네트워크 감시 — 프론트 → :8000/api/ask 만 호출, Ollama 직접 호출 없음
// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
test('⑦ 네트워크 | Ollama 직접 호출 0건 · /api/ask 경유 확인', async ({ page }) => {
  const illegalCalls: string[] = [];
  const apiAskUrls:   string[] = [];

  page.on('request', req => {
    const url = req.url();
    if (url.includes(OLLAMA_HOST) || url.includes(':11434')) {
      illegalCalls.push(url);
    }
    if (url.includes('/api/ask')) {
      apiAskUrls.push(url);
    }
  });

  await page.goto('/');

  // 하네스 모드 질문 (RAG 경로)
  await activateHarness(page);
  await ask(page, '직원식당 어디 있어?');

  // 바이브 모드 질문 (모델 직접 경로)
  await activateVibe(page);
  await ask(page, '안녕하세요');

  // ── 판정 ──
  expect(
    illegalCalls,
    `Ollama/11434 직접 호출 ${illegalCalls.length}건 감지:\n${illegalCalls.join('\n')}`,
  ).toHaveLength(0);

  expect(apiAskUrls.length, '/api/ask 호출이 2번 이상이어야 함').toBeGreaterThanOrEqual(2);

  for (const url of apiAskUrls) {
    expect(url, `${url} — :8000 을 통해야 함`).toMatch(/^http:\/\/127\.0\.0\.1:8000\//);
  }
});
