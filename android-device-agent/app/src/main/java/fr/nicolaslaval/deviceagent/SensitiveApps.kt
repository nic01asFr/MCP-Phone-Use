package fr.nicolaslaval.deviceagent

import java.util.Locale

/**
 * Apps dont l'ecran n'est jamais lu, capture ni touche a distance.
 *
 * La regle vit sur le telephone, pas sur le relais : elle tient meme si le relais
 * ou le client MCP est compromis. Une fenetre non identifiee est traitee comme
 * sensible. La liste n'est pas exhaustive (voir SECURITY.fr.md).
 */
object SensitiveApps {

    /** Apps precises, avec leurs sous-paquets : « a.b » couvre « a.b.c », jamais « a.bc ». */
    private val families = listOf(
        // Messages et courrier : ils recoivent aussi les codes de connexion.
        "com.google.android.apps.messaging", "com.android.mms", "com.samsung.android.messaging",
        "com.whatsapp", "org.thoughtcrime.securesms", "org.telegram", "com.facebook.orca",
        "com.google.android.gm", "com.android.email", "com.microsoft.office.outlook",
        "ch.protonmail", "com.fsck.k9", "com.google.android.dialer", "com.android.contacts",
        // Argent et identite, quand le nom ne contient aucun mot-cle ci-dessous.
        "fr.lcl.android", "com.revolut", "de.number26", "com.fortuneo", "fr.gouv", "fr.laposte",
        // Reglages et securite : un geste ici pourrait lever les protections.
        "com.android.settings", "com.miui.securitycenter", "com.miui.securityadd",
        "com.bigfatdot.deviceagent",
    )

    /** Mots presents dans le nom de paquet, en minuscules. */
    private val keywords = listOf(
        "bank", "banque", "banco", "bnpparibas", "creditagricole", "creditmutuel", "caisseepargne",
        "caisse-epargne", "boursorama", "societegenerale", "cic_prod", "cm_prod", "paypal", "wallet",
        "authenticator", "keepass", "bitwarden", "password", "lastpass", "dashlane",
        "packageinstaller", "permissioncontroller",
    )

    /**
     * Le systeme affiche-t-il autre chose que ses barres ? Le volet et les incrustations
     * montrent des messages et des codes ; les dialogues accordent des droits.
     */
    fun isSystemPanel(packageName: String?, windowHeight: Int, screenHeight: Int): Boolean =
        packageName == "com.android.systemui" && windowHeight * 10 > screenHeight

    fun isBlocked(packageName: String?, ownPackage: String): Boolean {
        val name = packageName?.lowercase(Locale.ROOT)
        if (name.isNullOrBlank() || name == ownPackage.lowercase(Locale.ROOT)) return true
        return families.any { name == it || name.startsWith("$it.") } || keywords.any { it in name }
    }
}
