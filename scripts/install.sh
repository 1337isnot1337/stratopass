#!/usr/bin/env bash
# Install only the pinned StratoPass executable. No sudo or shell startup edits.
set -euo pipefail
umask 077
unset TAR_OPTIONS GZIP

version=0.3.38
base=https://github.com/1337isnot1337/stratopass/releases/download/v$version
prefix=
from=

fail() { printf 'StratoPass install failed. %s\n' "$*" >&2; exit 1; }
while (( $# )); do
    case $1 in
        -h|--help)
            printf 'Usage: bash scripts/install.sh [--prefix DIR] [--from DIR]\n'
            exit 0 ;;
        --prefix|--from)
            [[ -n ${2:-} && $2 != --* ]] || fail "$1 needs a directory"
            if [[ $1 == --prefix ]]; then prefix=$2; else from=$2; fi
            shift 2 ;;
        *) fail "Unknown option $1" ;;
    esac
done

case $(uname -s) in
    Linux) os=linux ;;
    Darwin) os=macos ;;
    *) fail "Linux or macOS is required" ;;
esac
case $(uname -m) in
    x86_64) arch=x86_64 ;;
    aarch64|arm64) arch=arm64 ;;
    *) fail "x86_64 or ARM64 is required" ;;
esac
# A shell translated by Rosetta reports x86_64 even on Apple Silicon.
if [[ $os == macos && $arch == x86_64 ]] && [[ $(sysctl -in sysctl.proc_translated 2>/dev/null || :) == 1 ]]; then
    arch=arm64
fi
target=stratopass-$os-$arch
archive=$target.tar.gz
if command -v sha256sum >/dev/null; then sha=(sha256sum); else sha=(shasum -a 256); fi

# Hashes of bin/stratopass from verified v0.1.0 through v0.3.1 and v0.3.3 through v0.3.12 plus v0.3.14 through v0.3.37 archives.
legacy_release() {
    case $1:$2 in
        linux-x86_64:1462c6238339d737ac3e50a1e89379e50156bbc9e1edfcc624a5cdde2635d308) return 0 ;;
        linux-x86_64:bb5ca7ff7a94b51aa81427cb3a8633f1f8cf09ee3f5a2e07072a94abe1811337) return 0 ;;
        linux-arm64:e11679bd6bf74c62e998ee172c86cf5bc43c75c02240b49c471e949b3e4020cc) return 0 ;;
        macos-x86_64:d67aceee9048b6e610ff8548cb706ed037cad38cd356574a7c6094cc2f7a0f9e) return 0 ;;
        macos-arm64:4bf6a23ac6faef0d987322d043b455a522aa4125821dd7ebda09912b0027c07b) return 0 ;;
        linux-arm64:e618f463852507723c585627f4462c184dabe4efc2e29a082b2b3c4535695f8a) return 0 ;;
        linux-x86_64:5a2fb8422a16391fd30817483098ac523511e8f734291f14c508fe11fe84aeb7) return 0 ;;
        macos-arm64:0692243519ed31888671f56a6623a55a9e8cf5538328e1ce9799fb44d009d12a) return 0 ;;
        macos-x86_64:b0ac902b31dbabd6deb7847055a0d806d829a689fd4a356964362fcdbc128e37) return 0 ;;
        linux-arm64:9c873d903e09a9196988a0b4d53d0272ddf3a33d841a488a4041800300e116f3) return 0 ;;
        linux-x86_64:7ae1da01ba280eab26f8cfe2bcfc3eb8679ab6289bd3db190fc9ea56915917e4) return 0 ;;
        macos-arm64:473c4b43df353c5d4c3875fabb274ad075e0aa706553392656c1b1d94a79d1be) return 0 ;;
        macos-x86_64:3e559530d3c7e0179e11c0707208702cfa62d3d807ee699f7a1204bfabe6a172) return 0 ;;
        linux-arm64:e3f1ae0572c965b1ceb3269463dd6a2b2bb91b90fea5386bde417f8dab9b398b) return 0 ;;
        linux-x86_64:cd660b9bc68a76fea6280b5435fb04d25ced0d392908fc201b89db2b562a32ce) return 0 ;;
        macos-arm64:c87a20b6e9ebd611f2a393c28db1c6a2b04547a74947dcbe782c5b6bb408b919) return 0 ;;
        macos-x86_64:14a380eda678eff7ecf89eb72cabd5d235f4228b07f66ed2a886c5acec432713) return 0 ;;
        linux-arm64:38f4e19f2f30335ca027aefa37729acc411268b2f4c0c51af51294582981fa3f) return 0 ;;
        linux-x86_64:c7d87c75efe160a010d53fecf6efe4adee541bc3df1d0bffbde60a060f9136f6) return 0 ;;
        macos-arm64:2dbe8c026de64c4cbba8bb3803fcb55b6d4801469949b3feee5457d757e4f118) return 0 ;;
        macos-x86_64:d29a544e43110dd8ac01c129a2b7578d7155b97454ea0e05dc4a12e2780c4874) return 0 ;;
        linux-arm64:644edfe828119d7e1c436e3a968264cba2f3050943798cf9a36659f745c057d9) return 0 ;;
        linux-x86_64:0040ee5a7c2e3d6ac2688acefe59d4c380cc026c079c238bd7283ebdb9b2f7d2) return 0 ;;
        macos-arm64:7cdce7d4cb53d0de9d9593564cfc18db31a0c3754fb924dc2d8cd5a7d1539fb3) return 0 ;;
        macos-x86_64:3b9e588fd59ffdf745b3d1461d69afe575cbfb5acbbfe083400d401d087c0b61) return 0 ;;
        linux-arm64:60bc80cd9b67fd940113878b21b753f0fcb4ffbbea63182b1295a97978ecc100) return 0 ;;
        linux-x86_64:9fb879fb2feb9709432e69d58fdbdf3cef7033eb5cecee521da66c12967469ab) return 0 ;;
        macos-arm64:5481b648a65edc92db65d404e40169856d4919534ff103bfd7ff3d64ac4557a0) return 0 ;;
        macos-x86_64:ef5aebdcb6dbbe03bcd0d86a4cba7b4751d24f3dd7fd7c9cceacce55a271e778) return 0 ;;
        linux-arm64:763160cdbb749d173a16808ce9d03f68292fe899c810fb541ef722593b2d348c) return 0 ;;
        linux-x86_64:f720d1eb3f2b72509d82aa343826d91bbe01e97d3ceb3e5e7a4392ef31ef0645) return 0 ;;
        macos-arm64:3803cbff7af39816a22197a35ac67943c7e37cb952f262321b24ae2723b1eff2) return 0 ;;
        macos-x86_64:6d8458cb82b11651b9435086349fcca2653213bb3479e0ebb5cd809acb21409e) return 0 ;;
        linux-arm64:2392fcbeaa8038939310c5cb8b183846934b89385b9a568e7e9d7159de01bcfd) return 0 ;;
        linux-x86_64:f1233ab8409611e0518d931c6fbb6933c67aa3f1d53d72555e4c935ab1008786) return 0 ;;
        macos-arm64:566f65afa0e432cf3a5e6889d7930bd0a04bc35547dc0ec90dcfb4ffcdfb56e9) return 0 ;;
        macos-x86_64:7311e93009312909980782b875ba8686fabff08feebbc490db85644052346e89) return 0 ;;
        linux-arm64:b86c6cadf50281326f22c2f1bbb71440967b49bee99ee3698d87710c3bbd3db6) return 0 ;;
        linux-x86_64:e9c2000282c52fa1b151eefb5289294ee76ed7f54b6bd5d8afe9f6ecd3d9c109) return 0 ;;
        macos-arm64:38a4008ab9addd76b5c65121c21c4654dc6ed37d873f68c2d0bd0a27853435f0) return 0 ;;
        macos-x86_64:74bd722c172fb61ec6a9e84fce6e49bc99a849090b9c18c95b9cc7c010b94204) return 0 ;;
        linux-arm64:3956f3867e4337d4a7289520deb77523fa1f05cd14bbbd2fb5db04efae1065a4) return 0 ;;
        linux-x86_64:532d2b6295956a7bf4ef1b33b8d1f6e9fe12ac6b58f347623ef9316f390f2aee) return 0 ;;
        macos-arm64:583840ee303431030a6e52999606edabbe8597cabdf3944979b6e5fc87c0d9e8) return 0 ;;
        macos-x86_64:b3f85ddd3adac617b4d343e0ed5bfd1c81466fb50b9390c82804344f22717372) return 0 ;;
        linux-arm64:6b44210e607188d42c8aedd60094f48ebc7b7e7d8626e792c9c48c2f3bee3a15) return 0 ;;
        linux-x86_64:fc9de6bc135c726390541043dd232a1f12051ad95558ed3a5b46915c8464fb37) return 0 ;;
        macos-arm64:61e23ef606739121b8eb826061fbcb183d9058034d4ce33bdc793750c455261c) return 0 ;;
        macos-x86_64:46bcf964a3d309b95d7bebf8473556e3f097402f0909482321a8cd9700cbfefa) return 0 ;;
        linux-arm64:cb40f38ef8fe941d14da582be7ddb2a2dbb9ce473c2f51fc9679ed6bcc1dc9f6) return 0 ;;
        linux-x86_64:996c4fe2ee0f8ccd54c2c3e52f4830fda01b076c7e8a045729554df8fccdd10d) return 0 ;;
        macos-arm64:45c70d38675351bb8b5d4feaaf925eb8c559013143bfed69159e28f05e35d0ba) return 0 ;;
        macos-x86_64:231b3642366740a0441299632d98cd3cdf40ba057146dcea41e33cfc697d1efb) return 0 ;;
        linux-arm64:a1ec46b28a5bf891a939e45a6b40a9b05bccc5528cc8bd354abbd707562392ff) return 0 ;;
        linux-x86_64:98432cb4252267016c92c244209de16a225927bf745c40792944939887ba46b4) return 0 ;;
        macos-arm64:3699e37b8e53aec8682d5d06c9f48211d24acaa02197ebd81b8749ff029afd34) return 0 ;;
        macos-x86_64:988b9c67c87eda7fe5326fe82cfeed9e89cef9dee0fd759aec0594502bbfde70) return 0 ;;
        linux-arm64:c61ff794ae2cec978a8f5791afd8e5976eb94579bd7da4e6bc06e9e2bbe1f644) return 0 ;;
        linux-x86_64:28257f8a70e44cf02c76c87afd526b0d679e4d07241cb301d18d507c008247e3) return 0 ;;
        macos-arm64:0566406105582ff480a47fd8589f5ce42768718b8949f0cb989e1c4be66dcb97) return 0 ;;
        macos-x86_64:bba9aa196fd013222f636ab2b8cac6a6f42f452afb3cc545f4e7d475a0016515) return 0 ;;
        linux-arm64:191af561ae4547ec5125b641ef54523ece4b58e918c8f94b6020f16ce5fc21b3) return 0 ;;
        linux-x86_64:7aca5a701527190221eebd5220f4faed7145fe78ca957defcfac1178ff304526) return 0 ;;
        macos-arm64:80120b220a64610ec77f8b7e65bfb9551048fc82e37e8ccd50ecb71eec997d21) return 0 ;;
        macos-x86_64:fc627404a4eedb725fca506e17fdef441eb3abb446f55b6ce44557c9154ed684) return 0 ;;
        linux-arm64:2ef99ec6d65b8ec079b51a7fb26373bb20d8f9286eb0996112d4879a2119d669) return 0 ;;
        linux-x86_64:e96b4e9dfecf128ff8f57f23e8cf3badd07e2e225ded7b60d7e303887868457a) return 0 ;;
        macos-arm64:21e1e5f246861db219c95684966b60825b4683d8230abc17f9e69620a862ae52) return 0 ;;
        macos-x86_64:e63a0b2a74c9a2a93c4d0d4eb63ec2ac74df1c05d9d5724be9644c8c4956fac0) return 0 ;;
        linux-arm64:79807c94b8b096700a96c9028d46b92655096200b7b0fef1966e6f63062a3f26) return 0 ;;
        linux-x86_64:89b931e4e16a0f120f2c1d3d71b4cb97e2c343369f7d17760b87455af8973c06) return 0 ;;
        macos-arm64:08bee3d967d2bc8bd8c608c3aa90aa8fa199cbf974899a25fb828b997b25440c) return 0 ;;
        macos-x86_64:cb980d30783f60b183cf3a0280322e786311826d89b19b1d6b6ac24c148540ad) return 0 ;;
        linux-arm64:7f19128a59cdf1101c848774208e9805c41d7f7a819ff127b0e9be4a49037e3c) return 0 ;;
        linux-x86_64:98ebddb127119829085c1a9e82dbd57be1a1d4aa23b76920935372d2885be8c0) return 0 ;;
        macos-arm64:e7bba30638aa273b02e8f65c5448db963c9a4dbee36c8bc705b5cd6f9fc9e7a8) return 0 ;;
        macos-x86_64:aa959cfd65561bed8ddfe812f6c12c8b7d81b101e5b4d44cb4694d4a7261ab17) return 0 ;;
        linux-arm64:a80585f7dbfc90f9bb4c4aa5b290fbdd60d4f4efcfc0e76ddc7fdb9df5f8b133) return 0 ;;
        linux-x86_64:04949dfdd947b777b2cfacedb3bce694d7174d2476de09618b4a5a7fa606bffa) return 0 ;;
        macos-arm64:f7d438d345c715a8c47f9b28e8039f4aaf1ad8ca01accbe3454aa5f26fc030d9) return 0 ;;
        macos-x86_64:5b41796939d9a5a2f87364be3886fe25023f1b68774a5a47657abc0645e40f61) return 0 ;;
        linux-arm64:4479c454f90bf168a272c57692be26378d078f54a01d65ba2ca0119b0e4c5a15) return 0 ;;
        linux-x86_64:ad6376fecc2c3c4abd3d5dbdacc044116137ea7e65322bf73ab998611a55d215) return 0 ;;
        macos-arm64:ee17683fc3792d4d8716352008242f5b2fc607549454dce736d1ab19e164168f) return 0 ;;
        macos-x86_64:53ea84231ce910c9749162a796d1269742b07c59c3bc95ad35f92b339eefc21d) return 0 ;;
        linux-arm64:5326a573bba2d543a9ff8e32f8b2fde16b13c45c1583c134bc3b9d34bdbdeb1d) return 0 ;;
        linux-x86_64:473d488b80e93f0b9816522787edcd1a75bab728b4f34a76f4e80de4540e91be) return 0 ;;
        macos-arm64:0395ea05537fa6878a3025f5279279e6ebb40aa5cfffcb0c44e4de0f38850ca4) return 0 ;;
        macos-x86_64:3a419f14a598d2562fb8d7d54c72993533d32b2df510c7caf3c808280b9f6d85) return 0 ;;
        linux-arm64:78fcb0b5fd968626b03fef822820d3f897e96b5e99d1f8396145d853e12f6f3d) return 0 ;;
        linux-x86_64:735b799f5688b57ff322baff07931c9e3a8aaba9a93b574f5c3e36292c4c0492) return 0 ;;
        macos-arm64:b91ac2e6f346b6628735f385d02125ca3e964f390b1dd45f5c9f529224aa65bd) return 0 ;;
        macos-x86_64:c4fd1530687d786aae7949de1a8374d231fc0f6ccc2855a3288eb9f07e561507) return 0 ;;
        linux-arm64:bf342bf8cdefceb25dae7fc6e1569cf52c9a102644837d8498a4bedab0ff93aa) return 0 ;;
        linux-x86_64:f7a1225e5ab1db5907c78ab8622ed2fdbb2e90e5fbaf065eef6e0e6324769681) return 0 ;;
        macos-arm64:8571b2ff6aa8db7aff2a38a86d98477b4f9da762ba90d59f5b9d8139d3758a6e) return 0 ;;
        macos-x86_64:10e50aa5d1f1a116d9694a58c8d21a406c51571de7cf373ce04692d26eb6a8c2) return 0 ;;
        linux-arm64:a38952d5b0e9a099bde520a033a09d1ea1056c4ecaad9468342b824898c70079) return 0 ;;
        linux-x86_64:d4cdaefe8eb38495992fdf38b737ddc6c068a90e14fb281a5853e11bf7be7dee) return 0 ;;
        macos-arm64:8b784b71c105800d630062065ca8ec92a868ac73c203fd592ab71ae0271c7509) return 0 ;;
        macos-x86_64:9a5ec0de7ac67af87793fd8100ff5127e3c4a3cdbd8db5071ec36404c49ebf5a) return 0 ;;
        linux-arm64:5ce95926e4fbbc7e5f8c3e1c223392f8f1e29438eee4e5643623e17bb8f41f5a) return 0 ;;
        linux-x86_64:e1c42dfb8cc5c8303026de4fb3f77e3c3426c942d177fc5234614b9da17456da) return 0 ;;
        macos-arm64:69851897b4b8d2d9d35f29713d2014828de2524ad04e84557fc36ed525ccabf2) return 0 ;;
        macos-x86_64:90c663dc5e562d8a09280a9a98729593e8f25899341f81ff6b5c414ebcd32cca) return 0 ;;
        linux-arm64:52f181734992993f5bd33e5c84bbb0438be989aa73760974f9ad93e152c948f9) return 0 ;;
        linux-x86_64:b7a57b40a44308c9990c7f75a2f299e24ab50c95d71249eeb601889eee5fe2d8) return 0 ;;
        macos-arm64:cc98c4f15d99c76991f85e7189014575e29a220ea0a2b74dc52407e48c4f1b91) return 0 ;;
        macos-x86_64:fe29930f6c78ea593eebf1702d3ef2c74c514bc41084acfce06b714bcf89e674) return 0 ;;
        linux-arm64:1d404999bcde86fdb739ef96ab2dd84628aa22de512b1d92db02bb7d9caabb9a) return 0 ;;
        linux-x86_64:e5e1dd02665652c7ecac3d1333d86637a80d87780bc970fac87d7dc227848ac8) return 0 ;;
        macos-arm64:ac2566e346040834dca835fbd6bfa4d57548e73765bac74cc5d08cbff5f0c57e) return 0 ;;
        macos-x86_64:fd98c6a49170cbfc5c8c35607127448fc18bc0a73c0853d98c611695d198e1e7) return 0 ;;
        linux-arm64:acbd5a84bd1006f039116ac471f707bd5501e5469a77ca652518b507bede120a) return 0 ;;
        linux-x86_64:4f28dccd9bcb2602484c134e3becd5f2f68afb2dba08548f7a257155a66173e4) return 0 ;;
        macos-arm64:bb5a42dcdc5930fcedcb8c3ac28bee062395cb26b36477111fd434746a80572d) return 0 ;;
        macos-x86_64:32c0a37372be94642c8ddb3e3f5c35f8e7a0af12bb03ef64dc9618d874079ccf) return 0 ;;
        linux-arm64:f222e88123a64a9778fd8ff848a87149077684308709fa3fec02110301b46c36) return 0 ;;
        linux-x86_64:94e63ea1fd1b3012d50e2039334539848e80e41e49751f877b67f23d169b1d74) return 0 ;;
        macos-arm64:fc27f797c0a813ea0a3255ca2597faa9f264033e004325780f84862b949dc842) return 0 ;;
        macos-x86_64:de403adf5fef131b7012b9021a9d7906585d374634323c59ba4e660a01e12760) return 0 ;;
        linux-arm64:723d6872903bcdd9396c0a5d30c291a2cd48ef70f066c0177a2d330b4e95fb44) return 0 ;;
        linux-x86_64:ec9f45b656e911019ea513410315730cedb5df015ac6729d0675c05a48b2075b) return 0 ;;
        macos-arm64:cc3fee5f6e4917029a547e5fcd219b8a952cef7ac245a4c8608ea591c899fe1f) return 0 ;;
        macos-x86_64:643af2480e4cc01594979f5477273802ca74d40acdc2ee3454a87301d5d0d736) return 0 ;;
        linux-arm64:1f4224df1f30e252459ee23740d2d28b6912b49c7dc9ccad527721399f50e769) return 0 ;;
        linux-x86_64:3bce47187dc7cdabd543b760c2335b8a5af58c8346c37962150d3fb5604f7f9b) return 0 ;;
        macos-arm64:4a6e2f29d482684fc3a84d6c7a0c09f6944db4dcf5ca4a7cf8b87090122bf2af) return 0 ;;
        macos-x86_64:084eb506d62a8352a6ac4fd791f6f9afb1028cc41f733a797204dc053e34bc3d) return 0 ;;
        linux-arm64:3bf01260071ed6f6c068778770146c042fb2e1713d0b48e990e5c9610c6c5067) return 0 ;;
        linux-x86_64:72cff75c47cb56ed34466e88fc7ec2beefa5cca030c4dc3a5dc0fe8b09ef0168) return 0 ;;
        macos-arm64:c13e1b38bcae7b675dd9012bb62c08369541531c93cc3fdb3540fafb75903ad8) return 0 ;;
        macos-x86_64:eb10b467271e4d6d5ef3a89bff6a76d0e8e68f60e7920d762a2e4a7ae1c53705) return 0 ;;
        linux-arm64:e79bb70fe956cb8cf35c93d8d37db866bf90b97f7905406a748395b84a471bed) return 0 ;;
        linux-x86_64:a67aac25c6dde3a07439d22d906e57431ab08b7a8e111ec77177749348ea8e3c) return 0 ;;
        macos-arm64:aec5069633fc57abd6a97aaab73a6f99fdd2dc6fd9085b6288b7e71bc163fda9) return 0 ;;
        macos-x86_64:791cb1a6f42bf5ed10c5c45096fef0119a24768023a3e3058fb8edcab8edd81c) return 0 ;;
        linux-arm64:8cdfb742ceccc656005ac16458ae22a3bd15460418c5ea869fecc81511c97ece) return 0 ;;
        linux-x86_64:66d70e5b7b5007ef9d1797ec24d82fda2d0b2ab03d285b2ad879232e282c7126) return 0 ;;
        macos-arm64:10afe508e6b0e81bd72e2749fabeb219cb81a1dc60ce264399867f148f657552) return 0 ;;
        macos-x86_64:51e4dfbe395a1a5814822c7d2bc295e55e2f48f02370826b01d0250f15a1e134) return 0 ;;
        linux-arm64:fdba37b79a01582bafbbb88c16492d89eff6395ccdee164ff193988b69cf175c) return 0 ;;
        linux-x86_64:89d904d8eea9638e4685174ae19a4343478893dfea5fc066a3d20423206450e3) return 0 ;;
        macos-arm64:9fb139d367a00cc1d7f8e706a475283b9b2cddf2aa76e5939f8f068d6f6a898b) return 0 ;;
        macos-x86_64:99202b91d3dea7b0721b22cdf247369f69909be9cb7e4bef1cb0083b2fe48642) return 0 ;;
        linux-arm64:511696ea3ca7cb238f71513b3ed163f18e2de4337c9c92d8a057f092baf70ba0) return 0 ;;
        linux-x86_64:78844c1ce020d2fb9a179664f7b10824d7f3feecfb2d04229e8deb7a9b243149) return 0 ;;
        macos-arm64:7e5d11506b8db33df3cf6ce40b8d0dc89cf41f3b8c6d46a73520ad43dc88613f) return 0 ;;
        macos-x86_64:fcebb4a504d8739620e0e033da656534446ca490d3fc1974d31569f8d0aff5b6) return 0 ;;
        *) return 1 ;;
    esac
}

# Earlier Rosetta installs may have selected an Intel build on Apple Silicon.
intel_migration() {
    [[ $target == stratopass-macos-arm64 ]] && legacy_release macos-x86_64 "$1"
}

file_mode() {
    stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"
}

ensure_directory() {
    local dir=$1 mode
    if [[ ! -e $dir && ! -L $dir ]]; then mkdir -p "$dir"; fi
    [[ ! -L $dir && -d $dir && -O $dir ]] || fail "Refusing unsafe directory $dir"
    mode=$(file_mode "$dir")
    [[ $mode =~ ^[0-7]{1,4}$ ]] && (( (8#$mode & 022) == 0 )) ||
        fail "Refusing unsafe directory $dir"
}

[[ -n $prefix ]] || prefix=${HOME:?Set HOME or use --prefix}/.local
[[ $prefix == /* ]] || prefix=$PWD/$prefix
while [[ $prefix != / && $prefix == */ ]]; do prefix=${prefix%/}; done
[[ -z $from || $from == /* ]] || from=$PWD/$from
bin=${prefix%/}/bin
dest=$bin/stratopass
stamp=$bin/.stratopass.sha256
ensure_directory "$prefix"
ensure_directory "$bin"
[[ ! -L $dest && ( ! -e $dest || ( -f $dest && -x $dest ) ) ]] || fail "Refusing to replace $dest"
stage=$(mktemp -d "$bin/.stratopass.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
trap 'fail "Installation interrupted. Rerun the v$version installer with the same source to recover."' HUP INT TERM

# Check the local receipt before fetching anything. Pin the file and accept
# exactly one private, user-owned record. Never open a path supplied by the receipt.
saved=
saved_target=$target
if [[ -e $stamp || -L $stamp ]]; then
    [[ ! -L $stamp && -f $stamp ]] || fail "Refusing unsafe $stamp"
    ln "$stamp" "$stage/old-stamp"
    mode=$(file_mode "$stage/old-stamp")
    [[ ! -L $stage/old-stamp && -O $stage/old-stamp && $mode == 600 ]] || fail "Refusing unsafe $stamp"
    IFS= read -r -n 64 saved < "$stage/old-stamp" || fail "Invalid $stamp"
    if intel_migration "$saved"; then saved_target=stratopass-macos-x86_64; fi
    printf '%s  %s\n' "$saved" "$saved_target" > "$stage/check"
    [[ $saved =~ ^[0-9a-f]{64}$ ]] && cmp -s "$stage/check" "$stage/old-stamp" || fail "Invalid $stamp"
fi

fetch() {
    local file=$1
    if [[ -n $from ]]; then
        [[ -f $from/$file ]] || fail "Missing $from/$file"
        cp "$from/$file" "$stage/$file"
    else
        curl -q -fsSL --proto '=https' --proto-redir '=https' --connect-timeout 15 \
            --max-time 180 --retry 2 -o "$stage/$file" "$base/$file"
    fi
}

# Accept one GNU sha256sum record for this exact archive. Never open paths
# supplied by the checksum file.
fetch SHA256SUMS
record='^([[:xdigit:]]{64}) [ *](.+)$'
member=bin/stratopass
expected=
executable_digest=
while IFS= read -r line || [[ -n $line ]]; do
    line=${line%$'\r'}
    if [[ $line =~ $record && ${BASH_REMATCH[2]} == "$archive" ]]; then
        [[ -z $expected ]] || fail "Duplicate checksum for $archive"
        expected=${BASH_REMATCH[1]}
    elif [[ $line == '# '* && ${line:2} =~ $record && ${BASH_REMATCH[2]} == "$archive/$member" ]]; then
        [[ -z $executable_digest ]] || fail "Duplicate checksum for $member"
        executable_digest=${BASH_REMATCH[1]}
    fi
done < "$stage/SHA256SUMS"
[[ -n $expected ]] || fail "Missing checksum for $archive"
exe=$stage/stratopass
# A receipt is a hint, never proof. Only reuse a private copy after
# checking its bytes against the freshly fetched release manifest.
if [[ -z $from && -n $executable_digest && $saved == "$executable_digest" && $saved_target == "$target" &&
      ! -L $dest && -f $dest && -x $dest ]]; then
    cp "$dest" "$exe"
else
    fetch "$archive"
    actual=$("${sha[@]}" < "$stage/$archive")
    (shopt -s nocasematch; [[ ${actual%% *} == "$expected" ]]) || fail "SHA-256 mismatch for $archive"

    # Stream a single member to a file we name. Never unpack archive paths.
    [[ $(tar -tzf "$stage/$archive" "$member") == "$member" ]] || fail "Expected one $member"
    tar -xOzf "$stage/$archive" "$member" > "$exe"
fi
fresh=$("${sha[@]}" < "$exe")
fresh=${fresh%% *}
if [[ -n $executable_digest ]]; then
    (shopt -s nocasematch; [[ $fresh == "$executable_digest" ]]) || fail "SHA-256 mismatch for $member"
fi
chmod 755 "$exe"

# Lock the stable bin directory after downloading. The staged CLI locks
# a duplicate of fd 9 during its version check. Bash keeps the lock through
# both renames, without a lock file or an external flock command.
exec 9< "$bin"
reported=$("$exe" _install-lock <&9) || fail "Cannot lock $bin with the staged executable"
[[ $reported == "stratopass $version" ]] || fail "Expected stratopass $version"

installed() {
    exec 9<&-
    local selected
    printf 'Installed %s at %s\n' "$reported" "$dest"
    if ! selected=$(type -P stratopass); then
        printf 'Add %s to your PATH to run stratopass by name.\n' "$bin"
    elif [[ ! $selected -ef $dest ]]; then
        printf 'Another stratopass comes first on PATH. Run %s directly or put %s first on PATH.\n' "$dest" "$bin"
    fi
}

if [[ -L $stamp || ( -n $saved && ! $stamp -ef $stage/old-stamp ) || ( -z $saved && -e $stamp ) ]]; then
    # A peer may have finished during our download. Accept only an exact
    # match. Never use a changed receipt to authorize a replacement.
    printf '%s  %s\n' "$fresh" "$target" > "$stage/check"
    [[ ! -L $stamp && -f $stamp && -O $stamp && $(file_mode "$stamp") == 600 &&
       ! -L $dest && -f $dest && -x $dest ]] &&
        cmp -s "$stage/check" "$stamp" && cmp -s "$exe" "$dest" || fail "Changed during install: $stamp"
    installed
    exit 0
fi
if [[ $fresh != "$saved" || $target != "$saved_target" ]]; then
    printf '%s  %s\n' "$fresh" "$target" > "$stage/.stratopass.sha256"
    chmod 600 "$stage/.stratopass.sha256"
fi

# Link into the directory without clobbering a concurrent fresh install.
if [[ ! -e $dest && ! -L $dest ]]; then
    ln "$exe" "$bin/" || fail "Cannot install $dest"
elif [[ -L $dest || ! -f $dest || ! -x $dest ]]; then
    fail "Refusing to replace $dest"
elif ! cmp -s "$exe" "$dest"; then
    # Pin the inode while checking the old executable. Never run it.
    ln "$dest" "$stage/previous"
    actual=$("${sha[@]}" < "$stage/previous")
    actual=${actual%% *}
    if [[ $saved_target != "$target" ]]; then
        [[ $actual == "$saved" ]] || fail "Refusing to replace $dest"
    else
        legacy_release "$os-$arch" "$actual" || intel_migration "$actual" ||
            [[ -n $saved && $saved == "$actual" ]] || fail "Refusing to replace $dest"
    fi
    # An older installer may not participate in the directory lock.
    ln "$exe" "$stage/incoming"
    [[ ! -L $dest && $dest -ef $stage/previous ]] || fail "Changed during install: $dest"
    mv -f "$exe" "$bin/"
    exe=$stage/incoming
fi
check_destination() {
    [[ ! -L $dest && -f $dest && -x $dest ]] &&
        { [[ $dest -ef $exe ]] || cmp -s "$exe" "$dest"; } || fail "Changed during install: $dest"
}
check_destination
# Keep the verified executable if receipt publication fails. On retry, cmp
# above recognizes the same release and only the receipt needs replacing.
receipt_failed() {
    fail "Cannot record $stamp. Rerun the v$version installer with the same source to repair it."
}
if [[ -z $saved ]]; then
    ln "$stage/.stratopass.sha256" "$bin/" || receipt_failed
elif [[ $saved != "$fresh" || $saved_target != "$target" ]]; then
    [[ ! -L $stamp && $stamp -ef $stage/old-stamp ]] || fail "Changed during install: $stamp"
    mv -f "$stage/.stratopass.sha256" "$bin/" || receipt_failed
fi
check_destination
printf '%s  %s\n' "$fresh" "$target" > "$stage/check"
[[ ! -L $stamp && -f $stamp && -O $stamp && $(file_mode "$stamp") == 600 ]] &&
    cmp -s "$stage/check" "$stamp" || receipt_failed
installed
