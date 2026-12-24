package fr.nicolaslaval.deviceagent

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * Service de premier plan : fait tourner la boucle de polling tant qu'une
 * session est active, meme si MainActivity n'est plus au premier plan.
 * La notification persistante est obligatoire (Android) et volontaire ici :
 * c'est le signal visible que device-agent peut recevoir des commandes.
 *
 * Lit l'etat (server_url, session_token) depuis les memes SharedPreferences
 * que MainActivity — pas de duplication d'etat, juste deux lecteurs.
 */
class PollingService : Service() {

    companion object {
        private const val CHANNEL_ID = "device_agent_session"  // nouveau nom : Android fige l'importance d'un canal
        private const val NOTIF_ID = 1
        private const val ACTION_CUT = "fr.nicolaslaval.deviceagent.CUT"
        private const val HTTP_UNAUTHORIZED = 401

        fun start(context: Context) {
            ContextCompat.startForegroundService(context, Intent(context, PollingService::class.java))
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, PollingService::class.java))
        }
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var pollingJob: Job? = null

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
        startForeground(NOTIF_ID, buildNotification())
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_CUT) {
            cutFromNotification()
            return START_NOT_STICKY
        }
        startPollingLoop()
        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        pollingJob?.cancel()
        scope.cancel()
        super.onDestroy()
    }

    private fun prefs() = getSharedPreferences("device_agent_prefs", Context.MODE_PRIVATE)

    /** Fin de session, quelle qu'en soit la cause : plus de commandes, plus de capture. */
    private fun endSession() {
        prefs().edit().remove("session_token").apply()
        ScreenCaptureService.stop(this)
        stopSelf()
    }

    /** Bouton « Couper » : l'arret local est immediat, le relais est prevenu ensuite si possible. */
    private fun cutFromNotification() {
        val token = prefs().getString("session_token", null)
        val serverUrl = prefs().getString("server_url", null)
        pollingJob?.cancel()
        prefs().edit().remove("session_token").apply()
        ScreenCaptureService.stop(this)
        scope.launch {
            try {
                if (token != null && !serverUrl.isNullOrBlank()) RelayClient(serverUrl).disconnect(token)
            } catch (_: Exception) {
                // La session expire seule cote relais.
            }
            stopSelf()
        }
    }

    private fun startPollingLoop() {
        if (pollingJob?.isActive == true) return
        pollingJob = scope.launch {
            val prefs = prefs()
            val serverUrl = prefs.getString("server_url", null)
            if (serverUrl.isNullOrBlank()) {
                stopSelf()
                return@launch
            }
            val client = RelayClient(serverUrl)

            while (isActive) {
                val sessionToken = prefs.getString("session_token", null)
                if (sessionToken == null) {
                    stopSelf()
                    return@launch
                }
                try {
                    val response = client.pollCommands(sessionToken)
                    // org.json.optString retourne parfois litteralement "null" (texte) quand
                    // le champ JSON existe avec une valeur null -- exclusion explicite.
                    val clientName = response.optString("client_name", "")
                    if (clientName.isNotBlank() && clientName != "null") {
                        prefs.edit().putString("last_client_name", clientName).apply()
                    }
                    val commands = response.optJSONArray("commands")
                    if (commands != null) {
                        for (i in 0 until commands.length()) {
                            val cmd = commands.getJSONObject(i)
                            val commandId = cmd.getString("id")
                            val type = cmd.getString("type")
                            val params = cmd.optJSONObject("params") ?: JSONObject()
                            val result = if (type == "capture_screen") {
                                val screenService = ScreenCaptureService.instance
                                val control = ControlService.instance
                                val refusal = if (control == null) {
                                    JSONObject().put("ok", false).put("error", "AccessibilityService non actif")
                                } else {
                                    control.sensitiveScreenError()
                                }
                                if (refusal != null) {
                                    // Sans le service d'accessibilite on ne sait pas quelle app est
                                    // affichee : pas d'image plutot qu'une image au hasard.
                                    refusal
                                } else if (screenService == null) {
                                    JSONObject().put("ok", false).put("error", "Capture d'ecran non armee — bouton 'Armer la capture d'ecran' dans l'app")
                                } else {
                                    val jpeg = screenService.captureJpeg()
                                    val changed = control?.sensitiveScreenError()
                                    if (changed != null) {
                                        changed
                                    } else if (jpeg == null) {
                                        JSONObject().put("ok", false).put("error", "Capture indisponible pour le moment")
                                    } else {
                                        JSONObject()
                                            .put("ok", true)
                                            .put("jpeg_base64", android.util.Base64.encodeToString(jpeg, android.util.Base64.NO_WRAP))
                                    }
                                }
                            } else {
                                val service = ControlService.instance
                                if (service != null) {
                                    service.execute(type, params)
                                } else {
                                    JSONObject().put("ok", false).put("error", "AccessibilityService non actif")
                                }
                            }
                            client.submitResult(sessionToken, commandId, result)
                        }
                    }
                } catch (e: RelayException) {
                    if (e.httpCode == HTTP_UNAUTHORIZED) {
                        // Session expiree (30 min) ou fermee : seul un appui sur
                        // « Connecter », sur le telephone, en ouvre une autre.
                        endSession()
                        return@launch
                    }
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    // best-effort : erreur reseau ponctuelle, la boucle continue
                }
                delay(1500)
            }
        }
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            // Importance normale pour que « Couper » reste a portee de doigt, et non
            // range parmi les notifications silencieuses. Ni son ni vibration.
            val channel = NotificationChannel(
                CHANNEL_ID, "Telephone pilotable", NotificationManager.IMPORTANCE_DEFAULT
            ).apply {
                setSound(null, null)
                enableVibration(false)
            }
            (getSystemService(NotificationManager::class.java))?.createNotificationChannel(channel)
        }
    }

    private fun buildNotification(): Notification {
        val cut = PendingIntent.getService(
            this, 0,
            Intent(this, PollingService::class.java).setAction(ACTION_CUT),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("Téléphone pilotable à distance")
            .setContentText("Touche « Couper » pour arrêter tout de suite")
            .setSmallIcon(android.R.drawable.stat_sys_download_done)
            .setOngoing(true)
            // Publique (elle ne contient rien de prive) : sinon Android 15 masque son
            // contenu, et donc « Couper », pendant un partage d'ecran.
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .addAction(android.R.drawable.ic_menu_close_clear_cancel, "Couper", cut)
            .build()
    }
}
