"use client"

import { useEffect, useState, useCallback } from "react"
import { useRouter } from "next/navigation"
import { adminApi, AdminUser, AdminUserListResponse } from "@/lib/api"
import { useAdminSettings } from "@/lib/admin-settings"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Badge } from "@/components/ui/badge"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import { Label } from "@/components/ui/label"
import {
  Search,
  RefreshCw,
  ChevronLeft,
  ChevronRight,
  Plus,
  UserPlus,
  Loader2,
  CreditCard,
  LogIn,
  UserX,
  UserCheck,
  ArrowUp,
  ArrowDown,
  ArrowUpDown,
} from "lucide-react"
import { useToast } from "@/hooks/use-toast"
import { useAuth } from "@/lib/auth"
import { formatRefunds } from "@/lib/admin-refunds"

function formatRelativeTime(dateStr?: string): string {
  if (!dateStr) return "—"
  const date = new Date(dateStr)
  if (isNaN(date.getTime())) return "—"
  const now = new Date()
  const diffMs = now.getTime() - date.getTime()
  const diffMins = Math.floor(diffMs / 60000)
  if (diffMins < 1) return "just now"
  if (diffMins < 60) return `${diffMins}m ago`
  const diffHours = Math.floor(diffMins / 60)
  if (diffHours < 24) return `${diffHours}h ago`
  const diffDays = Math.floor(diffHours / 24)
  if (diffDays < 30) return `${diffDays}d ago`
  const diffMonths = Math.floor(diffDays / 30)
  if (diffMonths < 12) return `${diffMonths}mo ago`
  return `${Math.floor(diffMonths / 12)}y ago`
}

function formatFullDate(dateStr?: string): string {
  if (!dateStr) return "Never"
  const date = new Date(dateStr)
  if (isNaN(date.getTime())) return "Never"
  return date.toLocaleString()
}

export default function AdminUsersPage() {
  const router = useRouter()
  const { toast } = useToast()
  const { showTestData } = useAdminSettings()
  const { startImpersonation, user: currentUser } = useAuth()
  const [users, setUsers] = useState<AdminUser[]>([])
  const [loading, setLoading] = useState(true)
  const [total, setTotal] = useState(0)
  const [offset, setOffset] = useState(0)
  const [limit] = useState(20)
  const [hasMore, setHasMore] = useState(false)
  const [search, setSearch] = useState("")
  const [searchInput, setSearchInput] = useState("")
  const [sortBy, setSortBy] = useState<"created_at" | "last_login_at" | "credits" | "email">("created_at")
  const [sortOrder, setSortOrder] = useState<"asc" | "desc">("desc")

  // Credit dialog state
  const [creditDialogOpen, setCreditDialogOpen] = useState(false)
  const [selectedUser, setSelectedUser] = useState<AdminUser | null>(null)
  const [creditAmount, setCreditAmount] = useState("")
  const [creditReason, setCreditReason] = useState("")
  const [addingCredits, setAddingCredits] = useState(false)

  // Impersonation state - tracks which user is being impersonated (for loading indicator)
  const [impersonatingEmail, setImpersonatingEmail] = useState<string | null>(null)

  // Create user dialog state
  const [createDialogOpen, setCreateDialogOpen] = useState(false)
  const [newUserEmail, setNewUserEmail] = useState("")
  const [newUserDisplayName, setNewUserDisplayName] = useState("")
  const [newUserCredits, setNewUserCredits] = useState("")
  const [creatingUser, setCreatingUser] = useState(false)

  const loadUsers = useCallback(async () => {
    try {
      setLoading(true)
      const data = await adminApi.listUsers({
        limit,
        offset,
        search: search || undefined,
        sort_by: sortBy,
        sort_order: sortOrder,
        exclude_test: !showTestData,
      })
      setUsers(data.users)
      setTotal(data.total)
      setHasMore(data.has_more)
    } catch (err: any) {
      console.error("Failed to load users:", err)
      toast({
        title: "Error",
        description: err.message || "Failed to load users",
        variant: "destructive",
      })
    } finally {
      setLoading(false)
    }
  }, [limit, offset, search, sortBy, sortOrder, showTestData, toast])

  useEffect(() => {
    loadUsers()
  }, [loadUsers])

  const handleSearch = () => {
    setOffset(0)
    setSearch(searchInput)
  }

  const handleKeyPress = (e: React.KeyboardEvent) => {
    if (e.key === "Enter") {
      handleSearch()
    }
  }

  const handleAddCredits = async () => {
    if (!selectedUser || !creditAmount || !creditReason) return

    const amount = parseInt(creditAmount.trim(), 10)
    if (!Number.isInteger(amount) || amount < 1 || amount > 100000) {
      toast({
        title: "Invalid Amount",
        description: "Please enter a valid amount between 1 and 100,000",
        variant: "destructive",
      })
      return
    }

    try {
      setAddingCredits(true)
      await adminApi.addCredits(selectedUser.email, amount, creditReason)
      toast({
        title: "Credits Added",
        description: `Added ${creditAmount} credits to ${selectedUser.email}`,
      })
      setCreditDialogOpen(false)
      setCreditAmount("")
      setCreditReason("")
      setSelectedUser(null)
      loadUsers()
    } catch (err: any) {
      toast({
        title: "Error",
        description: err.message || "Failed to add credits",
        variant: "destructive",
      })
    } finally {
      setAddingCredits(false)
    }
  }

  const handleCreateUser = async () => {
    const email = newUserEmail.trim().toLowerCase()
    if (!email || !email.includes("@")) {
      toast({
        title: "Invalid Email",
        description: "Please enter a valid email address",
        variant: "destructive",
      })
      return
    }

    let credits = 0
    if (newUserCredits.trim()) {
      credits = parseInt(newUserCredits.trim(), 10)
      if (!Number.isInteger(credits) || credits < 0 || credits > 1000) {
        toast({
          title: "Invalid Credits",
          description: "Initial credits must be between 0 and 1,000",
          variant: "destructive",
        })
        return
      }
    }

    try {
      setCreatingUser(true)
      const result = await adminApi.createUser({
        email,
        display_name: newUserDisplayName.trim() || undefined,
        initial_credits: credits,
      })
      toast({
        title: "User Created",
        description: result.message,
      })
      setCreateDialogOpen(false)
      setNewUserEmail("")
      setNewUserDisplayName("")
      setNewUserCredits("")
      // Surface the new user in the list
      setSearchInput(email)
      setSearch(email)
      setOffset(0)
    } catch (err: any) {
      toast({
        title: "Error",
        description: err.message || "Failed to create user",
        variant: "destructive",
      })
    } finally {
      setCreatingUser(false)
    }
  }

  const handleImpersonate = async (user: AdminUser) => {
    // Don't allow impersonating yourself
    if (user.email === currentUser?.email) {
      toast({
        title: "Cannot Impersonate",
        description: "You cannot impersonate yourself",
        variant: "destructive",
      })
      return
    }

    setImpersonatingEmail(user.email)
    try {
      const success = await startImpersonation(user.email)
      if (success) {
        toast({
          title: "Impersonating User",
          description: `Now viewing as ${user.email}`,
        })
        // Redirect to main app to see the user's view
        router.push("/app")
      } else {
        // startImpersonation returned false - get the error from auth store
        const authError = useAuth.getState().error
        toast({
          title: "Impersonation Failed",
          description: authError || "Unable to impersonate user. Please try again.",
          variant: "destructive",
        })
      }
    } catch (err: any) {
      toast({
        title: "Error",
        description: err.message || "Failed to impersonate user",
        variant: "destructive",
      })
    } finally {
      setImpersonatingEmail(null)
    }
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">Users</h1>
          <p className="text-muted-foreground">
            Manage user accounts and credits
          </p>
        </div>
        <div className="flex gap-2">
          <Button size="sm" onClick={() => setCreateDialogOpen(true)}>
            <UserPlus className="w-4 h-4 mr-2" />
            Create User
          </Button>
          <Button variant="outline" size="sm" onClick={loadUsers} disabled={loading}>
            <RefreshCw className={`w-4 h-4 mr-2 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </Button>
        </div>
      </div>

      {/* Filters */}
      <div className="flex flex-col sm:flex-row gap-4">
        <div className="flex-1 flex gap-2">
          <Input
            placeholder="Search by email..."
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            onKeyDown={handleKeyPress}
            className="max-w-sm"
          />
          <Button variant="secondary" onClick={handleSearch}>
            <Search className="w-4 h-4" />
          </Button>
        </div>
        <div className="flex gap-2">
          <Select value={sortBy} onValueChange={(v) => setSortBy(v as any)}>
            <SelectTrigger className="w-[140px]">
              <SelectValue placeholder="Sort by" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="created_at">Created</SelectItem>
              <SelectItem value="last_login_at">Last Login</SelectItem>
              <SelectItem value="credits">Credits</SelectItem>
              <SelectItem value="email">Email</SelectItem>
            </SelectContent>
          </Select>
          <Select value={sortOrder} onValueChange={(v) => setSortOrder(v as any)}>
            <SelectTrigger className="w-[100px]">
              <SelectValue placeholder="Order" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="desc">Desc</SelectItem>
              <SelectItem value="asc">Asc</SelectItem>
            </SelectContent>
          </Select>
        </div>
      </div>

      {/* Table */}
      <div className="rounded-md border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead
                className="cursor-pointer select-none"
                onClick={() => { setSortBy("email"); setSortOrder(sortBy === "email" && sortOrder === "asc" ? "desc" : "asc"); setOffset(0) }}
                title="Sort by email"
              >
                <span className="flex items-center gap-1">
                  Email
                  {sortBy === "email" ? (sortOrder === "asc" ? <ArrowUp className="w-3 h-3" /> : <ArrowDown className="w-3 h-3" />) : <ArrowUpDown className="w-3 h-3 text-muted-foreground/50" />}
                </span>
              </TableHead>
              <TableHead className="hidden sm:table-cell">Role</TableHead>
              <TableHead
                className="text-right cursor-pointer select-none"
                onClick={() => { setSortBy("credits"); setSortOrder(sortBy === "credits" && sortOrder === "desc" ? "asc" : "desc"); setOffset(0) }}
                title="Sort by credits"
              >
                <span className="flex items-center justify-end gap-1">
                  Credits
                  {sortBy === "credits" ? (sortOrder === "asc" ? <ArrowUp className="w-3 h-3" /> : <ArrowDown className="w-3 h-3" />) : <ArrowUpDown className="w-3 h-3 text-muted-foreground/50" />}
                </span>
              </TableHead>
              <TableHead className="hidden lg:table-cell text-right">Spent</TableHead>
              <TableHead className="hidden lg:table-cell text-right">Refunds</TableHead>
              <TableHead className="hidden md:table-cell text-right">Jobs</TableHead>
              <TableHead
                className="hidden lg:table-cell cursor-pointer select-none"
                onClick={() => { setSortBy("created_at"); setSortOrder(sortBy === "created_at" && sortOrder === "desc" ? "asc" : "desc"); setOffset(0) }}
                title="Sort by creation date"
              >
                <span className="flex items-center gap-1">
                  Created
                  {sortBy === "created_at" ? (sortOrder === "asc" ? <ArrowUp className="w-3 h-3" /> : <ArrowDown className="w-3 h-3" />) : <ArrowUpDown className="w-3 h-3 text-muted-foreground/50" />}
                </span>
              </TableHead>
              <TableHead
                className="hidden md:table-cell cursor-pointer select-none"
                onClick={() => { setSortBy("last_login_at"); setSortOrder(sortBy === "last_login_at" && sortOrder === "desc" ? "asc" : "desc"); setOffset(0) }}
                title="Sort by last login"
              >
                <span className="flex items-center gap-1">
                  Last Login
                  {sortBy === "last_login_at" ? (sortOrder === "asc" ? <ArrowUp className="w-3 h-3" /> : <ArrowDown className="w-3 h-3" />) : <ArrowUpDown className="w-3 h-3 text-muted-foreground/50" />}
                </span>
              </TableHead>
              <TableHead className="text-right">Actions</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {loading ? (
              <TableRow>
                <TableCell colSpan={9} className="text-center py-8">
                  <Loader2 className="w-6 h-6 animate-spin mx-auto text-muted-foreground" />
                </TableCell>
              </TableRow>
            ) : users.length === 0 ? (
              <TableRow>
                <TableCell colSpan={9} className="text-center py-8 text-muted-foreground">
                  No users found
                </TableCell>
              </TableRow>
            ) : (
              users.map((user) => (
                <TableRow
                  key={user.email}
                  className="cursor-pointer hover:bg-muted/50"
                  onClick={() => router.push(`/admin/users/detail?email=${encodeURIComponent(user.email)}`)}
                  title="View user details"
                >
                  <TableCell className="font-medium max-w-[180px] sm:max-w-[260px]">
                    <span className="block truncate">{user.display_name || user.email}</span>
                    {user.display_name && (
                      <span className="text-muted-foreground text-sm block truncate">
                        {user.email}
                      </span>
                    )}
                    {user.repeat_refunder && <Badge variant="destructive">Repeat refunds</Badge>}
                  </TableCell>
                  <TableCell className="hidden sm:table-cell">
                    <Badge variant={user.role === "admin" ? "default" : "secondary"}>
                      {user.role}
                    </Badge>
                  </TableCell>
                  <TableCell className="text-right">{user.credits}</TableCell>
                  <TableCell className="hidden lg:table-cell text-right text-sm text-muted-foreground">
                    {(user.total_spent ?? 0) > 0 ? `$${((user.total_spent ?? 0) / 100).toFixed(2)}` : "—"}
                  </TableCell>
                  <TableCell className="hidden lg:table-cell text-right text-sm text-muted-foreground">
                    {formatRefunds(user) ?? "—"}
                  </TableCell>
                  <TableCell className="hidden md:table-cell text-right">
                    {user.total_jobs_created ?? 0} / {user.total_jobs_completed ?? 0}
                  </TableCell>
                  <TableCell className="hidden lg:table-cell text-sm text-muted-foreground" title={formatFullDate(user.created_at)}>
                    {formatRelativeTime(user.created_at)}
                  </TableCell>
                  <TableCell className="hidden md:table-cell text-sm text-muted-foreground" title={formatFullDate(user.last_login_at)}>
                    {formatRelativeTime(user.last_login_at)}
                  </TableCell>
                  <TableCell className="text-right">
                    <div className="flex justify-end gap-1" onClick={(e) => e.stopPropagation()}>
                      <Button
                        variant="ghost"
                        size="icon"
                        onClick={() => {
                          setSelectedUser(user)
                          setCreditDialogOpen(true)
                        }}
                        title="Add credits"
                      >
                        <Plus className="w-4 h-4" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon"
                        onClick={() => handleImpersonate(user)}
                        title="Impersonate user"
                        disabled={user.email === currentUser?.email || impersonatingEmail !== null}
                      >
                        {impersonatingEmail === user.email ? (
                          <Loader2 className="w-4 h-4 animate-spin" />
                        ) : (
                          <LogIn className="w-4 h-4" />
                        )}
                      </Button>
                    </div>
                  </TableCell>
                </TableRow>
              ))
            )}
          </TableBody>
        </Table>
      </div>

      {/* Pagination */}
      <div className="flex items-center justify-between">
        <p className="text-sm text-muted-foreground">
          {total === 0 ? "No users found" : `Showing ${offset + 1}-${Math.min(offset + users.length, total)} of ${total} users`}
        </p>
        <div className="flex gap-2">
          <Button
            variant="outline"
            size="sm"
            onClick={() => setOffset(Math.max(0, offset - limit))}
            disabled={offset === 0}
          >
            <ChevronLeft className="w-4 h-4" />
            Previous
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => setOffset(offset + limit)}
            disabled={!hasMore}
          >
            Next
            <ChevronRight className="w-4 h-4" />
          </Button>
        </div>
      </div>

      {/* Add Credits Dialog */}
      <Dialog open={creditDialogOpen} onOpenChange={setCreditDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Add Credits</DialogTitle>
            <DialogDescription>
              Add credits to {selectedUser?.email}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4 py-4">
            <div className="space-y-2">
              <Label htmlFor="amount">Amount</Label>
              <Input
                id="amount"
                type="number"
                min="1"
                placeholder="Enter amount"
                value={creditAmount}
                onChange={(e) => setCreditAmount(e.target.value)}
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="reason">Reason</Label>
              <Input
                id="reason"
                placeholder="e.g., Beta reward, Support credit"
                value={creditReason}
                onChange={(e) => setCreditReason(e.target.value)}
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCreditDialogOpen(false)}>
              Cancel
            </Button>
            <Button
              onClick={handleAddCredits}
              disabled={!creditAmount || !creditReason || addingCredits}
            >
              {addingCredits && <Loader2 className="w-4 h-4 mr-2 animate-spin" />}
              Add Credits
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Create User Dialog */}
      <Dialog open={createDialogOpen} onOpenChange={setCreateDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Create User</DialogTitle>
            <DialogDescription>
              Create an account for someone who hasn&apos;t logged in yet, so you can
              grant credits, submit jobs on their behalf, or impersonate them. They
              can log in later via magic link with the same email.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4 py-4">
            <div className="space-y-2">
              <Label htmlFor="new-user-email">Email</Label>
              <Input
                id="new-user-email"
                type="email"
                placeholder="user@example.com"
                value={newUserEmail}
                onChange={(e) => setNewUserEmail(e.target.value)}
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="new-user-display-name">Display Name (optional)</Label>
              <Input
                id="new-user-display-name"
                placeholder="e.g., Jane Singer"
                value={newUserDisplayName}
                onChange={(e) => setNewUserDisplayName(e.target.value)}
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="new-user-credits">Initial Credits (optional)</Label>
              <Input
                id="new-user-credits"
                type="number"
                min="0"
                max="1000"
                placeholder="0"
                value={newUserCredits}
                onChange={(e) => setNewUserCredits(e.target.value)}
              />
              <p className="text-sm text-muted-foreground">
                If set, these replace the automatic welcome credit on first login.
              </p>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCreateDialogOpen(false)}>
              Cancel
            </Button>
            <Button onClick={handleCreateUser} disabled={!newUserEmail.trim() || creatingUser}>
              {creatingUser && <Loader2 className="w-4 h-4 mr-2 animate-spin" />}
              Create User
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
