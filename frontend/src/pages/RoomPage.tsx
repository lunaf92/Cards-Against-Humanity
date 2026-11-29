import { Suspense, useEffect } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { useAuthStore } from '../stores/authStore'
import { useRoomStore } from '../stores/roomStore'
import { Notices } from '../components/Notices'
import { ConnectionBanner } from '../components/ConnectionBanner'
import LobbyView from '../views/LobbyView'
import { gameModule } from '../games'
import GameOverView from '../views/GameOverView'

export default function RoomPage() {
  const { roomId } = useParams<{ roomId: string }>()
  const navigate = useNavigate()
  const connect = useRoomStore((s) => s.connect)
  const disconnect = useRoomStore((s) => s.disconnect)
  const room = useRoomStore((s) => s.room)
  const game = useRoomStore((s) => s.game)
  const gameOver = useRoomStore((s) => s.gameOver)
  const fatalError = useRoomStore((s) => s.fatalError)
  const me = useAuthStore((s) => s.user)

  const meId = me?.id

  useEffect(() => {
    if (!roomId || !meId) return
    connect(roomId, meId)
    return () => disconnect()
  }, [roomId, meId, connect, disconnect])

  if (fatalError) {
    return (
      <main className="screen center stack">
        <p className="error">{fatalError}</p>
        <button className="btn primary" onClick={() => navigate('/')}>
          Back to home
        </button>
      </main>
    )
  }

  if (!room || !me) {
    return (
      <main className="screen center">
        <ConnectionBanner />
        <div className="spinner" aria-label="Connecting" />
      </main>
    )
  }

  // The running game's own screen, chosen by the game_id in game.state.
  const Screen = game?.status === 'active' ? gameModule(game.game_id)?.Screen : undefined

  let body
  if (gameOver || room.status === 'finished') body = <GameOverView meId={me.id} />
  else if (game?.status === 'active' && !Screen) body = <UnknownGame gameId={game.game_id} />
  else if (Screen)
    body = (
      <Suspense fallback={<div className="screen center"><div className="spinner" aria-label="Loading game" /></div>}>
        <Screen meId={me.id} />
      </Suspense>
    )
  else body = <LobbyView meId={me.id} />

  return (
    <>
      <ConnectionBanner />
      {body}
      <Notices />
    </>
  )
}

// The server runs a game this build of the app doesn't know (an older frontend).
function UnknownGame({ gameId }: { gameId: string }) {
  return (
    <main className="screen center stack">
      <p className="error">This room is playing a game this app can't show yet ({gameId}). Try reloading.</p>
    </main>
  )
}
