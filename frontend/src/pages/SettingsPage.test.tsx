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

const user = {
  id: 'u1', username: 'me@example.com', display_name: 'me', email: 'me@example.com', created_at: '2026-11-29T00:00:00',
}

describe('SettingsPage', () => {
  beforeEach(() => {
    cleanup()
    updateMe.mockReset()
    useAuthStore.setState({ user, status: 'signed_in' })
    render(<MemoryRouter><SettingsPage /></MemoryRouter>)
  })

  it('changes the display name and shows the unchanged login', async () => {
    expect(screen.getByText('me@example.com')).toBeTruthy()
    updateMe.mockResolvedValue({ ...user, display_name: 'Federico' })
    fireEvent.change(screen.getByLabelText('Display name'), { target: { value: '  Federico ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save name' }))

    expect(await screen.findByText(/Name saved/)).toBeTruthy()
    expect(updateMe).toHaveBeenCalledWith({ display_name: 'Federico' })
    expect(useAuthStore.getState().user?.display_name).toBe('Federico')
  })

  it("shows the server's reason when saving fails", async () => {
    updateMe.mockRejectedValue(new ApiError(422, 'Display name can\'t be empty'))
    fireEvent.change(screen.getByLabelText('Display name'), { target: { value: 'Alessandro' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save name' }))

    expect((await screen.findByRole('alert')).textContent).toBe("Display name can't be empty")
    expect(useAuthStore.getState().user?.display_name).toBe('me')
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
