import { useEffect, useState } from 'react'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'
import { ApiError, drawGiveaway, getGiveaway, previewParticipants } from '../api/client'
import type { Giveaway, ParticipantsPreview } from '../api/types'
import { AdminTokenField } from '../components/AdminTokenField'
import { sourceLabel } from '../lib/sources'

/** Данные, которые форма на главной передаёт сразу после запуска розыгрыша
 * (по ним показываем разовую сводку по загруженным комментариям). */
interface GiveawayPageLocationState {
  preview?: ParticipantsPreview
}

function formatDate(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleString('ru-RU', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

/**
 * Экран запущенного розыгрыша: счётчик участников + «ПРОВЕСТИ РОЗЫГРЫШ».
 *
 * Всё состояние берётся с сервера по id, поэтому экран можно открыть заново
 * в любой момент, с любого устройства и после закрытия вкладки — счётчик
 * продолжает тикать, розыгрыш никуда не пропадает.
 */
export function GiveawayPage() {
  const { id } = useParams<{ id: string }>()
  const giveawayId = Number(id)
  const location = useLocation()
  const navigate = useNavigate()

  const justLoaded =
    (location.state as GiveawayPageLocationState | null)?.preview ?? null

  const [giveaway, setGiveaway] = useState<Giveaway | null>(null)
  const [preview, setPreview] = useState<ParticipantsPreview | null>(justLoaded)
  const [notFound, setNotFound] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const isDrawn = giveaway?.status === 'DRAWN'
  // Невалидный id (/giveaway/abc) — это не «ещё не загрузилось», поэтому
  // проверяем при рендере, а не через setState внутри эффекта.
  const invalidId = !giveawayId || Number.isNaN(giveawayId)

  useEffect(() => {
    if (invalidId) return
    getGiveaway(giveawayId)
      .then(setGiveaway)
      .catch(() => setNotFound(true))
  }, [giveawayId, invalidId])

  // Счётчик обновляется сам: у Telegram-розыгрыша участники прибавляются
  // постоянно, у остальных — показываем актуальное число на момент загрузки.
  useEffect(() => {
    if (invalidId || isDrawn) return
    let cancelled = false
    const poll = async () => {
      try {
        const p = await previewParticipants(giveawayId)
        if (!cancelled) setPreview(p)
      } catch {
        // временная сетевая ошибка — просто попробуем на следующем тике
      }
    }
    poll()
    const interval = setInterval(poll, 4000)
    return () => {
      cancelled = true
      clearInterval(interval)
    }
  }, [giveawayId, invalidId, isDrawn])

  async function handleDraw() {
    if (!giveawayId) return
    setError(null)
    setLoading(true)
    try {
      const result = await drawGiveaway(giveawayId)
      navigate(`/draw/${giveawayId}`, { state: result })
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Не удалось провести розыгрыш.')
      setLoading(false)
    }
  }

  if (notFound || invalidId) {
    return (
      <div className="page">
        <div className="page-inner">
          <div className="brand">Random.ЕКБ ГИД</div>
          <h1 className="title">Розыгрыш не найден</h1>
          <p className="subtitle">Возможно, ссылка устарела — откройте список на главной странице.</p>
          <button className="btn btn-secondary" onClick={() => navigate('/')}>
            На главную
          </button>
        </div>
      </div>
    )
  }

  if (!giveaway) {
    return (
      <div className="page">
        <div className="centered">
          <div className="spinner" />
        </div>
      </div>
    )
  }

  const participantsCount = preview?.participants_after_rules ?? giveaway.participants_count
  const winnersCount = giveaway.winners_count
  const backupsCount = giveaway.backup_winners_count
  const notEnoughParticipants = participantsCount < winnersCount

  return (
    <div className="page">
      <div className="page-inner">
        <div className="brand">Random.ЕКБ ГИД</div>

        <h1 className="title">{giveaway.title || 'Розыгрыш'}</h1>
        <p className="subtitle">
          {sourceLabel(giveaway.source)} · запущен {formatDate(giveaway.created_at)}
        </p>

        <AdminTokenField />

        {error && <div className="error-box">{error}</div>}

        <div className="card">
          <div className="counter-block">
            <div className="counter-value">{participantsCount}</div>
            <div className="counter-label">участников{!isDrawn ? ' сейчас' : ''}</div>
          </div>
          {!isDrawn && (
            <p className="field-hint" style={{ textAlign: 'center' }}>
              Число обновляется само каждые несколько секунд. Вкладку можно закрыть — розыгрыш
              сохранён на сервере, сюда можно вернуться с любого устройства.
            </p>
          )}
        </div>

        {justLoaded && (
          <div className="card">
            <div className="stat-row">
              <span className="stat-label">Всего комментариев / событий</span>
              <span className="stat-value">{justLoaded.total_comments}</span>
            </div>
            {justLoaded.unique_users !== null && (
              <div className="stat-row">
                <span className="stat-label">Уникальных пользователей</span>
                <span className="stat-value">{justLoaded.unique_users}</span>
              </div>
            )}
            {justLoaded.repeated_comments !== null && (
              <div className="stat-row">
                <span className="stat-label">Повторных комментариев</span>
                <span className="stat-value">{justLoaded.repeated_comments}</span>
              </div>
            )}
          </div>
        )}

        <div className="card">
          <div className="stat-row">
            <span className="stat-label">Победителей</span>
            <span className="stat-value">{winnersCount}</span>
          </div>
          {backupsCount > 0 && (
            <div className="stat-row">
              <span className="stat-label">Запасных</span>
              <span className="stat-value">{backupsCount}</span>
            </div>
          )}
          {giveaway.post_url && giveaway.source !== 'import' && (
            <div className="stat-row">
              <span className="stat-label">Пост</span>
              <span className="stat-value">
                <a href={giveaway.post_url} target="_blank" rel="noreferrer">
                  открыть →
                </a>
              </span>
            </div>
          )}
          <div className="stat-row">
            <span className="stat-label">Статус</span>
            <span className="stat-value">{isDrawn ? 'проведён' : 'идёт'}</span>
          </div>
        </div>

        {isDrawn ? (
          <>
            <p className="field-hint" style={{ marginBottom: 16 }}>
              Розыгрыш уже проведён — повторно запустить его нельзя.
            </p>
            <button className="btn btn-primary" onClick={() => navigate(`/draw/${giveaway.id}`)}>
              ПОКАЗАТЬ РЕЗУЛЬТАТ
            </button>
            <div style={{ height: 12 }} />
            <Link className="btn btn-secondary" to={`/result/${giveaway.public_id}`} target="_blank">
              ПУБЛИЧНАЯ СТРАНИЦА РЕЗУЛЬТАТА
            </Link>
          </>
        ) : (
          <>
            {notEnoughParticipants && (
              <div className="error-box">
                Недостаточно участников: {participantsCount} доступно, а победителей требуется{' '}
                {winnersCount}. Дождитесь новых участников и обновите страницу.
              </div>
            )}
            <button
              className="btn btn-primary"
              onClick={handleDraw}
              disabled={loading || notEnoughParticipants}
            >
              {loading ? 'Запускаем…' : 'ПРОВЕСТИ РОЗЫГРЫШ'}
            </button>
          </>
        )}

        <div style={{ height: 12 }} />
        <button className="btn btn-ghost" onClick={() => navigate('/')} disabled={loading}>
          На главную
        </button>
      </div>
    </div>
  )
}
