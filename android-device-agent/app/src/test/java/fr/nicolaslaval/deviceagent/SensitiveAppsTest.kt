package fr.nicolaslaval.deviceagent

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SensitiveAppsTest {

    private val own = "io.github.nic01asfr.mcpphoneuse"

    private fun blocked(name: String?) = SensitiveApps.isBlocked(name, own)

    @Test
    fun banquesMessagesEtMotsDePasseSontBloques() {
        listOf(
            "net.bnpparibas.mescomptes", "fr.creditagricole.androidapp", "com.paypal.android.p2pmobile",
            "com.whatsapp", "com.google.android.apps.messaging", "com.android.mms", "com.google.android.gm",
            "com.x8bit.bitwarden", "com.google.android.apps.authenticator2", "fr.gouv.franceidentite",
        ).forEach { assertTrue(it, blocked(it)) }
    }

    @Test
    fun lesReglagesEtLApplicationElleMemeSontBloques() {
        listOf(
            "com.android.settings", "com.miui.securitycenter", "com.google.android.packageinstaller",
            "com.miui.packageinstaller", "com.google.android.permissioncontroller", own,
        ).forEach { assertTrue(it, blocked(it)) }
    }

    @Test
    fun uneFenetreInconnueEstBloquee() {
        assertTrue(blocked(null))
        assertTrue(blocked(""))
    }

    @Test
    fun lesAppsOrdinairesPassent() {
        // com.google.android.gms ne doit pas etre pris pour com.google.android.gm.
        listOf(
            "com.android.chrome", "com.google.android.gms", "com.google.android.apps.maps",
            "com.miui.home", "com.android.systemui", "com.bigfatdot.capture",
        ).forEach { assertFalse(it, blocked(it)) }
    }

    @Test
    fun unPanneauDuSystemeEstBloqueMaisPasSesBarres() {
        val ui = "com.android.systemui"
        // Volet ouvert, ecran verrouille, dialogue de consentement, message en incrustation.
        listOf(1280, 640, 160).forEach { assertTrue("$it", SensitiveApps.isSystemPanel(ui, it, 1280)) }
        // Barre d'etat, barre de navigation.
        listOf(48, 96).forEach { assertFalse("$it", SensitiveApps.isSystemPanel(ui, it, 1280)) }
        assertFalse(SensitiveApps.isSystemPanel("com.android.chrome", 1280, 1280))
    }

    @Test
    fun laCasseNeContournePasLeBlocage() {
        assertTrue(blocked("Com.WhatsApp"))
    }
}
