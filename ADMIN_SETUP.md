# Admin dashboard: how to start (5 minutes)

1. **Make yourself the owner.** In Render > Environment set `ADMIN_USERNAMES` to your username (comma-separated for more than one). On the next start that account becomes **super admin**. Redeploy.
2. **Open** `https://YOUR-APP/admin` and sign in with your normal email and password.
3. **Set up two-factor (first sign-in only).**
   - Install an authenticator app (Google Authenticator, Microsoft Authenticator, Authy, 1Password).
   - Add an account > "Enter a setup key" > type the key shown on the page.
   - Type the 6-digit code, press **Turn on two-factor**.
   - **Save the 8 recovery codes** (download the file). They are shown only once and each works one time if you lose your phone.
   - Do this straight away after deploying: until an admin has done it, anyone who knows that admin's password could do it first.
4. From now on: email + password + code. Sessions end after 30 minutes of no activity or 8 hours in total.
5. **Sensitive actions** (ban, verification decisions, adding/removing admins, giving coins) ask for a fresh code from your app. If it says the code is wrong, wait for the next code to appear (a code can be used once).

## Roles
| Role | Can do |
|---|---|
| Super admin | everything, including team, roles, resetting other admins' 2FA, giving coins |
| Administrator | users (with email/IP), bans, verification, reports, security log, ads |
| Moderator | reports and bans. Never sees email or IP addresses |
| Support | read-only user list and verification status. No email or IP |
| Analyst | totals and charts only |

Add admins on the **Team and roles** page (super admin only). The person must already have a normal account.

## If you are locked out
* Lost your phone: sign in with a **recovery code** in the code box.
* Lost phone and codes: another super admin resets your 2FA on the Team page.
* Nobody can get in: run on the server `python scripts/admin_reset_2fa.py YOUR_USERNAME`, then sign in and set up again.
* Changing `SECRET_KEY` resets everybody's 2FA (the keys are derived from it). Use the script above afterwards.

## The app's own admin screen
The Flutter app has an admin screen for verification requests that signs in with a normal login (no 2FA). It still works, but only for verification. When you no longer need it, set `ADMIN_APP_TOKEN_ACCESS=false` in Render to switch it off completely.
