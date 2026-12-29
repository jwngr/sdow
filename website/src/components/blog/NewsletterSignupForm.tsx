import noop from 'lodash/noop';
import React, {useState} from 'react';

import {Button} from '../common/Button';
import styles from './NewsletterSignupForm.module.css';

export const NewsletterSignupForm: React.FC = () => {
  const [email, setEmail] = useState('');
  const [firstName, setFirstName] = useState('');

  return (
    <div className={styles.wrapper}>
      <div className={styles.intro}>
        <p>Enjoy this content?</p>
        <p>
          Subscribe to my low-volume newsletter to get notified when a new post is published or when
          I release content from one of my other projects.
        </p>
      </div>

      <form
        className={styles.form}
        method="post"
        action="//jwn.us15.list-manage.com/subscribe/post?u=d19fa80c86cc4e9017baf4f4b&amp;id=46d31d866a"
        name="mc-embedded-subscribe-form"
        target="_blank"
        rel="noopener"
        noValidate
      >
        <input
          className={styles.formInput}
          type="email"
          name="EMAIL"
          placeholder="Email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
        />

        <input
          className={styles.formInput}
          type="text"
          name="FNAME"
          placeholder="First name"
          value={firstName}
          onChange={(e) => setFirstName(e.target.value)}
        />

        {/* From MailChimp: do not remove this or risk form bot signups */}
        <input
          className={styles.hiddenBotInput}
          type="text"
          name="b_d19fa80c86cc4e9017baf4f4b_46d31d866a"
          tabIndex={-1}
          value=""
          onChange={noop}
        />

        <Button className={styles.subscribeButton}>Subscribe</Button>
      </form>
    </div>
  );
};
