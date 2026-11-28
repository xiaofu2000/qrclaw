import { AlarmClock, CheckCircle2, Moon, Play, RefreshCw, Save } from 'lucide-react'
import type { ConfigFormState } from './useSettingsWorkspace'
import type { ScheduleModel } from './useScheduleStatus'
import type { HeartbeatRecord } from './scheduleApi'
import { HEARTBEAT_STATUS, describeDreamRecord, describeInterval, formatScheduleTime } from './scheduleFormat'
import './schedule.css'

type ScheduleSectionProps = {
  form: ConfigFormState
  dirty: boolean
  saving: boolean
  updateForm: (patch: Partial<ConfigFormState>) => void
  saveConfig: () => void | Promise<void>
  schedule: ScheduleModel
}

/** 设置页「定时任务」区块：心跳、定时整理记忆的开关与时间，以及服务端读到的执行状态。 */
export function ScheduleSection({ form, dirty, saving, updateForm, saveConfig, schedule }: ScheduleSectionProps) {
  const heartbeat = schedule.status?.heartbeat
  const dream = schedule.status?.dream_schedule
  const latest: HeartbeatRecord | undefined = heartbeat?.history[0]

  return (
    <section className="settings-card" id="settings-schedule" aria-labelledby="heading-schedule">
      <div className="settings-card-header">
        <div className="settings-card-title">
          <AlarmClock size={19} aria-hidden="true" />
          <div>
            <h2 id="heading-schedule">定时任务</h2>
            <p>服务开着的时候，Agent 会按这里的设置自己定期干活：一是「心跳」，定期执行你写在 HEARTBEAT.md 里的任务；二是每天定时整理一次长期记忆。</p>
          </div>
        </div>
        <div className="settings-actions">
          <button type="button" disabled={schedule.loading || !schedule.available} onClick={schedule.refresh}>
            <RefreshCw size={15} aria-hidden="true" className={schedule.loading ? 'spin' : undefined} />刷新
          </button>
        </div>
      </div>

      {schedule.error && <p className="schedule-error" role="alert">{schedule.error}</p>}
      {schedule.notice && <p className="schedule-notice" role="status"><CheckCircle2 size={14} aria-hidden="true" />{schedule.notice}</p>}

      <form className="settings-form" onSubmit={event => { event.preventDefault(); void saveConfig() }}>
        <div className="schedule-block">
          <label className="settings-checkbox-row">
            <input type="checkbox" checked={form.heartbeatEnabled}
              onChange={event => updateForm({ heartbeatEnabled: event.target.checked })} />
            <span>开启心跳</span>
          </label>
          <p className="schedule-hint">
            心跳就像闹钟：每隔一段时间，Agent 会在后台派一个子 Agent 把 HEARTBEAT.md 里列出的任务做一遍（比如「检查测试是否通过」）。
            文件里没有任务条目时只是空转，不会调用模型。服务刚启动时要先等满一个间隔才第一次执行。
          </p>
          <label className="schedule-field">
            <span>间隔（秒）<small className="field-badge">{describeInterval(Number(form.heartbeatInterval))}</small></span>
            <input type="number" min={60} step={60} value={form.heartbeatInterval}
              onChange={event => updateForm({ heartbeatInterval: event.target.value })} />
          </label>
          {heartbeat && (
            <dl className="schedule-status" aria-label="心跳状态">
              <div><dt>任务文件</dt><dd><code title={heartbeat.file}>{heartbeat.file}</code>{heartbeat.has_tasks ? '' : '（还没有写任务）'}</dd></div>
              <div><dt>上次执行</dt><dd>{formatScheduleTime(heartbeat.last_run_at)}</dd></div>
              <div><dt>下次执行</dt><dd>{heartbeat.running ? '正在执行…' : heartbeat.enabled ? formatScheduleTime(heartbeat.next_run_at) : '已关闭'}</dd></div>
              <div><dt>最近结果</dt><dd>{latest ? `${HEARTBEAT_STATUS[latest.status] ?? latest.status}${latest.reason && latest.status !== 'done' ? `：${latest.reason}` : ''}` : '还没有执行过'}</dd></div>
            </dl>
          )}
          {heartbeat && heartbeat.history.length > 0 && (
            <details className="schedule-history">
              <summary>最近 {heartbeat.history.length} 次心跳记录</summary>
              <ol>
                {heartbeat.history.map((record, index) => (
                  <li key={`${record.started_at}-${index}`}>
                    <div className="schedule-history-head">
                      <span>{formatScheduleTime(record.started_at)}</span>
                      <span className={`settings-badge ${record.status === 'done' ? 'active' : record.status === 'failed' ? 'failed' : 'neutral'}`}>
                        {HEARTBEAT_STATUS[record.status] ?? record.status}
                      </span>
                      <span className="muted">{record.trigger === 'manual' ? '手动执行' : '按间隔自动执行'}</span>
                    </div>
                    {record.tasks.length > 0 && <p className="schedule-history-tasks">任务：{record.tasks.join('；')}</p>}
                    {(record.result || record.reason) && <p className="schedule-history-result">{record.result || record.reason}</p>}
                  </li>
                ))}
              </ol>
            </details>
          )}
          <div className="schedule-inline-actions">
            <button type="button" disabled={schedule.starting || !schedule.available || Boolean(heartbeat?.running)}
              onClick={() => void schedule.runHeartbeat()}>
              <Play size={14} aria-hidden="true" />{heartbeat?.running ? '心跳执行中…' : '立即执行一次心跳'}
            </button>
          </div>
        </div>

        <div className="schedule-block">
          <label className="settings-checkbox-row">
            <input type="checkbox" checked={form.dreamScheduleEnabled}
              onChange={event => updateForm({ dreamScheduleEnabled: event.target.checked })} />
            <span><Moon size={14} aria-hidden="true" /> 每天定时整理记忆</span>
          </label>
          <p className="schedule-hint">
            整理记忆（也叫「做梦」）会回顾最近的对话，合并重复、修正过时的记忆页面。开启后每天到设定时间自动发起一次，
            但<b>不会自动生效</b>：结果要你到「记忆库 → 整理记忆」里检查后点「切换」才会替换现有记忆。
            为了稳妥，以下情况会跳过当天：没有新对话、已有整理在进行、上次的结果你还没处理；到点时服务没开着也不会补跑。
            不过如果已经超过 48 小时没有整理过（比如每天到点时电脑都在休眠），服务开着时会自动补一次。
          </p>
          <label className="schedule-field">
            <span>每天几点（本地时间）</span>
            <input type="time" value={form.dreamScheduleTime}
              onChange={event => updateForm({ dreamScheduleTime: event.target.value })} />
          </label>
          {dream && (
            <dl className="schedule-status" aria-label="定时整理状态">
              <div><dt>下次触发</dt><dd>{dream.enabled ? formatScheduleTime(dream.next_run_at) : '已关闭'}</dd></div>
              <div><dt>上次触发</dt><dd>{describeDreamRecord(dream.last)}</dd></div>
            </dl>
          )}
        </div>

        <p className="schedule-hint">也可以直接在对话里对 Agent 说「整理一下记忆」，它会在后台发起一次整理。</p>

        <div className="settings-form-footer">
          <button type="submit" className="settings-btn-primary" disabled={saving}>
            <Save size={15} aria-hidden="true" />{saving ? '正在保存…' : '保存定时任务设置'}
          </button>
          {dirty && <span className="muted">有未保存的修改（和上方「模型与运行参数」一起保存）</span>}
        </div>
      </form>
    </section>
  )
}
