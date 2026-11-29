import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/http'
import { useAuthStore } from '../stores/authStore'
import SettingsPage from './SettingsPage'

const updateMe = vi.fn()
vi.mock('../api/endpoints', () => ({
  authApi: { updateMe: (patch: unknown) => updateMe(patch), me: vi.fn(), logout: vi.fn() },
}))

const user = { id: 'u1', username: 'me@example.com', email: null, created_at: '2026-11-29T00:00:00' }

describe('SettingsPage', () => {
  beforeEach(() => {
    cleanup()
    updateMe.mockReset()
    useAuthStore.setState({ user, status: 'signed_in' })
    render(<MemoryRouter><SettingsPage /></MemoryRouter>)
  })

  it('renames the user and updates the signed-in name', async () => {
    updateMe.mockResolvedValue({ ...user, username: 'Federico' })
    fireEvent.change(screen.getByLabelText('Your name'), { target: { value: '  Federico ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save name' }))

    expect(await screen.findByText(/Name saved/)).toBeTruthy()
    expect(updateMe).toHaveBeenCalledWith({ username: 'Federico' })
    expect(useAuthStore.getState().user?.username).toBe('Federico')
  })

  it("shows the server's reason when the name is taken", async () => {
    updateMe.mockRejectedValue(new ApiError(409, 'Username already taken'))
    fireEvent.change(screen.getByLabelText('Your name'), { target: { value: 'Alessandro' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save name' }))

    expect((await screen.findByRole('alert')).textContent).toBe('Username already taken')
    expect(useAuthStore.getState().user?.username).toBe('me@example.com')
  })

  it('sends the current password with a new one', async () => {
    updateMe.mockResolvedValue(user)
    fireEvent.change(screen.getByLabelText('Current password'), { target: { value: 'oldpass123' } })
    fireEvent.change(screen.getByLabelText('New password'), { target: { value: 'newpass123' } })
    fireEvent.click(screen.getByRole('button', { name: 'Change password' }))

    expect(await screen.findByText('Password changed.')).toBeTruthy()
    expect(updateMe).toHaveBeenCalledWith({ current_password: 'oldpass123', password: 'newpass123' })
  })
})
