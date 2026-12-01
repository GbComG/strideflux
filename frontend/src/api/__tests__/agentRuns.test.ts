import { afterEach, describe, expect, it, vi } from 'vitest';
import { getAgentRun, startAgentRun, watchAgentRun } from '../agentRuns';

function json(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
}

afterEach(() => vi.unstubAllGlobals());

describe('agentRuns API', () => {
  it('提交任务时带上 prompt 与时区', async () => {
    const fetchMock = vi.fn(async (_input: string, init?: RequestInit) => {
      expect(init?.method).toBe('POST');
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      expect(body.prompt).toBe('总结本周训练');
      expect(body.time_zone).toBe('Asia/Shanghai');
      return json({
        run_id: 'r1', session_id: 's1', status: 'running',
        finish_reason: null, final_text: '', error: null, events: [],
      });
    });
    vi.stubGlobal('fetch', fetchMock);

    const run = await startAgentRun('总结本周训练');
    expect(run.run_id).toBe('r1');
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('查询快照走 GET /agent/runs/{id}', async () => {
    const fetchMock = vi.fn(async (_input: string) => json({
      run_id: 'r9', session_id: 's9', status: 'completed',
      finish_reason: 'completed', final_text: 'ok', error: null, events: [],
    }));
    vi.stubGlobal('fetch', fetchMock);
    const run = await getAgentRun('r9');
    expect(run.status).toBe('completed');
    expect(String(fetchMock.mock.calls[0][0])).toContain('/agent/runs/r9');
  });

  it('订阅 SSE 时按帧回调，直到流结束', async () => {
    const frames = [
      'event: run\ndata: {"type":"run_started"}\n\n',
      'event: run\ndata: {"type":"tool_call_started","tool":"mcp__strideflux__training_load"}\n\n',
      'event: run\ndata: {"type":"answer","text":"本周 43.34 km"}\n\n',
    ];
    const encoder = new TextEncoder();
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const frame of frames) controller.enqueue(encoder.encode(frame));
        controller.close();
      },
    });
    vi.stubGlobal('fetch', vi.fn(async () => new Response(body, {
      status: 200, headers: { 'Content-Type': 'text/event-stream' },
    })));

    const seen: string[] = [];
    const controller = new AbortController();
    await watchAgentRun('r1', (event) => seen.push(event.type), controller.signal);

    expect(seen).toEqual(['run_started', 'tool_call_started', 'answer']);
  });

  it('非 SSE 响应明确报错，而不是静默成功', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ code: 'X' }, 200)));
    const controller = new AbortController();
    await expect(watchAgentRun('r1', () => undefined, controller.signal)).rejects.toMatchObject({
      code: 'AGENT_SSE_UNAVAILABLE',
    });
  });
});
