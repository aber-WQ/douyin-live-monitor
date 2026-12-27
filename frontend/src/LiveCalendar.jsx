import React, {useEffect, useState} from 'react';
import './live-calendar.css';

const WEEKDAYS = ['一', '二', '三', '四', '五', '六', '日'];

export function LiveCalendar({id, monthRevision}) {
  const [calendar, setCalendar] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      try {
        const response = await fetch(`/api/streamers/${encodeURIComponent(id)}/live-calendar`, {
          cache: 'no-store', signal: controller.signal,
        });
        if (!response.ok) throw Error('暂时无法读取直播日期');
        setCalendar(await response.json());
      } catch (failure) {
        if (!controller.signal.aborted) setError(failure.message);
      }
    }
    load();
    return () => controller.abort();
  }, [id, monthRevision]);

  if (error) return <p className="form-error" role="alert">{error}</p>;
  if (!calendar) return <p className="muted" role="status">正在读取直播日期…</p>;

  const {month, today, days} = calendar;
  const [year, monthNumber] = month.split('-').map(Number);
  const firstColumn = (new Date(Date.UTC(year, monthNumber - 1, 1)).getUTCDay() + 6) % 7;
  const monthLength = new Date(Date.UTC(year, monthNumber, 0)).getUTCDate();
  const observed = new Set(days);

  return <>
    <div className="live-calendar-summary">
      <strong>{year} 年 {monthNumber} 月</strong>
      <span>本月已记录 <b>{days.length}</b> 天</span>
    </div>
    <div className="live-calendar-grid" aria-hidden="true">
      {WEEKDAYS.map(day => <span className="live-calendar-weekday" key={day}>{day}</span>)}
      {Array.from({length: firstColumn}, (_, i) => <span key={`blank-${i}`}/>)}
      {Array.from({length: monthLength}, (_, i) => {
        const date = `${month}-${String(i + 1).padStart(2, '0')}`;
        return <span key={date} className={`live-calendar-day${observed.has(date) ? ' observed' : ''}${date === today ? ' today' : ''}`}
          title={`${date} · ${observed.has(date) ? '已记录在播' : '无在播记录'}`}>{i + 1}</span>;
      })}
    </div>
    <p className="live-calendar-dates">
      {days.length ? <><b>直播日期</b> {days.map(day => `${Number(day.slice(-2))} 日`).join('、')}</> : '本月暂无在播记录'}
    </p>
    <p className="muted live-calendar-note">按北京时间统计软件确认在播的日期，同一天多场计 1 天。</p>
  </>;
}
