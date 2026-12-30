from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible


@deconstructible
class PrivateChequeStorage(FileSystemStorage):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault('location', settings.BASE_DIR / 'private_media')
        super().__init__(*args, **kwargs)

    def url(self, name):
        raise NotImplementedError('Cheque images must be served through the authorized view.')
